"""arch-check and arch-split (S53): the findings in the domain packages, the split that keeps the effective object."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent
sys.path.insert(0, str(TOOLS))

from creatio_schemas import EntitySchema  # noqa: E402
from creatio_schemas.describe.architecture import COLUMNS, DEFAULT, REQUIRED, Config, arch_check, arch_split  # noqa: E402

CONFIG = {"levels": [{"level": 1, "package": "UsrModel", "dependsOn": ["CrtBase"]}, {"level": 4, "packages": ["UsrDomain"]}]}


def workspace(root: Path) -> Path:
    """UsrPkg (the objects fixture: a replacing Account with its cached base, UsrOrder, UsrOrderStatus) and UsrDomain, a domain
    package that defines UsrThing (a lookup column at UsrOrderStatus) and adds two columns to Account, one required with a default."""
    fixtures = TOOLS / "objects" / "tests" / "fixtures"
    ws = root / "packages"
    shutil.copytree(fixtures / "UsrPkg", ws / "UsrPkg")
    shutil.copytree(fixtures / ".creatio-bases", root / ".creatio-bases")
    shutil.copytree(fixtures / ".creatio-bases" / "UsrPkg", root / ".creatio-bases" / "UsrDomain")
    domain = ws / "UsrDomain"
    shutil.copytree(fixtures / "UsrPkg", domain)
    shutil.rmtree(domain / "Schemas")
    shutil.rmtree(domain / "Resources")
    d = json.loads((domain / "descriptor.json").read_text("utf-8-sig"))
    d["Descriptor"].update({"Name": "UsrDomain", "UId": "11111111-2222-4333-8444-555555555555",
                            "DependsOn": [{"Name": "UsrPkg", "UId": d["Descriptor"]["UId"]}, {"Name": "CrtBase", "UId": "22222222-2222-4333-8444-555555555555"}]})
    (domain / "descriptor.json").write_text(json.dumps(d), "utf-8")
    layer = EntitySchema.create_replacing(domain, "Account")
    layer.add_column("UsrRating", "Integer", "Rating", default=3, required=True)
    layer.add_column("UsrNote", "ShortText", "Note")
    layer.save()
    thing = EntitySchema.create(domain, "UsrThing", "Thing")
    thing.add_column("UsrKind", "Lookup", "Kind", ref="UsrOrderStatus")
    thing.save()
    return ws


def columns_of(layer: EntitySchema) -> dict[str, dict]:
    return {c["A2"]: c for c in layer.own_columns()}


def test_check_lists_definitions_and_new_columns_in_the_domains_only():
    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace(Path(tmp))
        text, code = arch_check(ws, Config(CONFIG))
        assert code == 1, text
        lines = text.splitlines()
        assert "object  UsrThing defined in UsrDomain: move to UsrModel (1 own columns)" in lines, text
        assert "columns Account in UsrDomain: 2 new (UsrRating*=, UsrNote): split to UsrModel   (* required, = default: stay in the domain layer)" in lines, text
        assert not any("UsrOrder" in ln for ln in lines), "UsrPkg is not a domain: its objects are not findings"
        assert lines[-1].startswith("1 object(s) defined outside UsrModel, 1 layer(s) adding columns; domains: UsrDomain; UsrModel does not exist yet"), lines[-1]
        cfg = {"levels": CONFIG["levels"], "exceptions": [{"schema": "UsrThing", "package": "UsrDomain", "why": "retired"}]}
        text, code = arch_check(ws, Config(cfg))
        assert code == 1 and "keep    UsrThing in UsrDomain (exception: retired)" in text and "object  UsrThing" not in text, text
        try:
            Config({"levels": [{"level": 4, "packages": ["UsrDomain"]}]})
            raise AssertionError("a config without level 1 must be refused")
        except ValueError as e:
            assert "level" in str(e)


def test_split_moves_the_definition_and_the_columns_and_keeps_the_effective_object():
    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace(Path(tmp))
        before = columns_of(EntitySchema(ws / "UsrDomain", "Account"))
        thing_uid = EntitySchema(ws / "UsrDomain", "UsrThing").uid
        text, code = arch_split(ws, Config(CONFIG))
        assert code == 0 and text.endswith("(dry run; --apply writes)") and not (ws / "UsrModel").exists(), text
        assert "create  UsrModel (a plain package)" in text and "depends UsrModel: gains CrtBase, UsrPkg" in text and "depends UsrDomain: gains UsrModel" in text, text
        text, code = arch_split(ws, Config(CONFIG), apply=True)
        assert code == 0 and text.endswith("split 2 finding(s) into UsrModel"), text
        # the definition: the same UId, the package UId of level 1, gone from the domain
        model = EntitySchema(ws / "UsrModel", "UsrThing")
        assert model.uid == thing_uid and not model.replacing and [c["A2"] for c in model.own_columns()] == ["UsrKind"]
        assert model.delta.value("MetaData.Schema.B6") == json.loads((ws / "UsrModel" / "descriptor.json").read_text("utf-8-sig"))["Descriptor"]["UId"]
        assert not (ws / "UsrDomain" / "Schemas" / "UsrThing").exists() and (ws / "UsrModel" / "Resources" / "UsrThing.Entity").is_dir()
        # the columns: level 1 holds them with their UIds and captions, without the required flag and the default
        l1 = EntitySchema(ws / "UsrModel", "Account")
        after = columns_of(l1)
        assert l1.replacing and set(after) == {"UsrRating", "UsrNote"} and {c["UId"] for c in after.values()} == {c["UId"] for c in before.values()}
        assert REQUIRED not in after["UsrRating"] and DEFAULT not in after["UsrRating"] and after["UsrRating"]["A3"] == l1.uid
        assert l1.resources.get("Columns.UsrRating.Caption") == "Rating" and l1.resources.get("Columns.UsrNote.Caption") == "Note"
        # the domain layer: the flag and the default as lines on the inherited column, nothing else of its own
        domain = EntitySchema(ws / "UsrDomain", "Account")
        assert not domain.own_columns() and domain.resources.get("Columns.UsrRating.Caption") is None
        uid = before["UsrRating"]["UId"]
        assert domain.delta.value(f'{COLUMNS}.["{uid}"].{REQUIRED}') == before["UsrRating"][REQUIRED]
        assert domain.delta.value(f'{COLUMNS}.["{uid}"].{DEFAULT}') == before["UsrRating"][DEFAULT]
        assert f"Account layer of UsrDomain: kept (2 line(s) of its own)" in text, text
        # the effective column set is the same: level 1's dict plus the domain's lines equals the column before the split
        rebuilt = dict(after["UsrRating"], **{k: domain.delta.value(f'{COLUMNS}.["{uid}"].{k}') for k in (REQUIRED, DEFAULT)})

        def same(c):  # A3 / A4 (created / modified in schema) name the layer the column sits in: the one thing that changes
            return {k: v for k, v in c.items() if k not in ("A3", "A4")}
        assert same(rebuilt) == same(before["UsrRating"]) and same(after["UsrNote"]) == same(before["UsrNote"])
        # dependencies and the gate afterwards
        names = [e["Name"] for e in json.loads((ws / "UsrModel" / "descriptor.json").read_text("utf-8-sig"))["Descriptor"]["DependsOn"]]
        assert names == ["CrtBase", "UsrPkg"], names
        assert "UsrModel" in [e["Name"] for e in json.loads((ws / "UsrDomain" / "descriptor.json").read_text("utf-8-sig"))["Descriptor"]["DependsOn"]]
        text, code = arch_check(ws, Config(CONFIG))
        assert code == 0 and text.startswith("0 object(s) defined outside UsrModel, 0 layer(s) adding columns"), text
        assert EntitySchema(ws / "UsrModel", "Account").validate() == [] and EntitySchema(ws / "UsrModel", "UsrThing").validate() == []


def test_split_stops_on_a_lookup_that_lives_in_a_domain_and_deletes_an_emptied_layer():
    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace(Path(tmp))
        # a second domain whose column points at UsrThing, still defined in UsrDomain: a cycle unless UsrThing moves first
        other = ws / "UsrOther"
        shutil.copytree(ws / "UsrDomain", other)
        shutil.rmtree(other / "Schemas")
        shutil.rmtree(other / "Resources")
        d = json.loads((other / "descriptor.json").read_text("utf-8-sig"))
        d["Descriptor"].update({"Name": "UsrOther", "UId": "33333333-2222-4333-8444-555555555555", "DependsOn": [{"Name": "UsrDomain", "UId": "11111111-2222-4333-8444-555555555555"}]})
        (other / "descriptor.json").write_text(json.dumps(d), "utf-8")
        shutil.copytree(Path(tmp) / ".creatio-bases" / "UsrDomain", Path(tmp) / ".creatio-bases" / "UsrOther")
        layer = EntitySchema.create_replacing(other, "Account")
        layer.add_column("UsrThing", "Lookup", "Thing", ref="UsrThing")
        layer.save()
        both = Config({"levels": [{"level": 1, "package": "UsrModel"}, {"level": 4, "packages": ["UsrDomain", "UsrOther"]}]})
        text, code = arch_split(ws, both, schemas=["Account"], apply=True)  # Account only: UsrThing stays in the domain UsrDomain
        assert code == 1 and "stop    cycle: Account.UsrThing -> UsrThing defined in UsrDomain, which must depend on UsrModel: move UsrThing first" in text, text
        assert not (ws / "UsrModel").exists(), "a stop writes nothing"
        only_other = Config({"levels": [{"level": 1, "package": "UsrModel"}, {"level": 4, "packages": ["UsrOther"]}]})
        text, code = arch_split(ws, only_other)
        assert code == 0 and "depends UsrModel: gains UsrDomain" in text, text  # UsrDomain is no domain here: level 1 may depend on it
        text, code = arch_split(ws, both, apply=True)
        assert code == 0 and "Account layer of UsrOther: nothing of its own left, deleted" in text, text
        assert not (other / "Schemas" / "Account").exists() and not (other / "Resources" / "Account.Entity").exists()
        l1 = EntitySchema(ws / "UsrModel", "Account")
        assert {c["A2"] for c in l1.own_columns()} == {"UsrRating", "UsrNote", "UsrThing"}
        assert l1.column("UsrThing")["S4"] == EntitySchema(ws / "UsrModel", "UsrThing").uid


def test_split_stops_on_a_level_1_that_depends_on_a_loser_and_on_a_column_name_added_twice():
    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace(Path(tmp))
        model = ws / "UsrModel"
        (model / "Schemas").mkdir(parents=True)
        d = json.loads((ws / "UsrDomain" / "descriptor.json").read_text("utf-8-sig"))
        d["Descriptor"].update({"Name": "UsrModel", "UId": "44444444-2222-4333-8444-555555555555", "DependsOn": [{"Name": "UsrDomain", "UId": "11111111-2222-4333-8444-555555555555"}]})
        (model / "descriptor.json").write_text(json.dumps(d), "utf-8")
        text, code = arch_split(ws, Config(CONFIG), apply=True)
        assert code == 1 and "stop    cycle: UsrModel depends on UsrDomain, which loses schemas to it" in text, text
        shutil.rmtree(model)
        other = ws / "UsrOther"
        shutil.copytree(ws / "UsrDomain", other)
        shutil.rmtree(other / "Schemas")
        shutil.rmtree(other / "Resources")
        d = json.loads((other / "descriptor.json").read_text("utf-8-sig"))
        d["Descriptor"].update({"Name": "UsrOther", "UId": "33333333-2222-4333-8444-555555555555", "DependsOn": [{"Name": "UsrPkg", "UId": "x"}]})
        (other / "descriptor.json").write_text(json.dumps(d), "utf-8")
        shutil.copytree(Path(tmp) / ".creatio-bases" / "UsrDomain", Path(tmp) / ".creatio-bases" / "UsrOther")
        layer = EntitySchema.create_replacing(other, "Account")
        layer.add_column("UsrNote", "ShortText", "Note again")  # UsrDomain adds UsrNote too: two UIds, one name
        layer.save()
        both = Config({"levels": [{"level": 1, "package": "UsrModel"}, {"level": 4, "packages": ["UsrDomain", "UsrOther"]}]})
        text, code = arch_split(ws, both, apply=True)
        assert code == 1 and "stop    conflict: Account.UsrNote added by UsrDomain and UsrOther (two UIds): one of them goes by hand first" in text, text
        assert not (ws / "UsrModel").exists()
        # a layer whose only line of its own takes the required flag off an inherited column is a customisation: kept, not deleted
        layer = EntitySchema(other, "Account")
        layer.remove_column("UsrNote")
        layer.add_column("UsrExtra", "ShortText", "Extra")  # a new column, so the layer is a finding
        rating = EntitySchema(ws / "UsrDomain", "Account").column("UsrRating")["UId"]
        layer.delta.put("-", f'{COLUMNS}.["{rating}"].{REQUIRED}', None)
        layer.save()
        text, code = arch_split(ws, both, apply=True)
        assert code == 0 and "Account layer of UsrOther: kept (1 line(s) of its own)" in text, text
        kept = EntitySchema(other, "Account")
        assert kept.delta.find(f'{COLUMNS}.["{rating}"].{REQUIRED}', "-") is not None and not kept.own_columns()


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                import traceback
                traceback.print_exc()
                print("FAIL", name, e)
    sys.exit(1 if failed else 0)
