"""Mask one OData record for use in a backend case."""

from datetime import date
from decimal import Decimal
from xml.etree import ElementTree

from creatio_schemas.files import new_uid
from creatio_schemas.records import guid, ident

SYSTEM = {"Id", "CreatedOn", "CreatedBy", "CreatedById", "ModifiedOn", "ModifiedBy", "ModifiedById", "ProcessListeners"}
EDM = "{http://docs.oasis-open.org/odata/ns/edm}"
NUMERIC = {"Edm.Byte", "Edm.SByte", "Edm.Int16", "Edm.Int32", "Edm.Int64", "Edm.Single", "Edm.Double", "Edm.Decimal"}
SKIP_TERMS = {"Computed": "computed", "Immutable": "read-only"}


def masked_record(env, entity: str, record_id: str | None = None) -> tuple[dict, dict, dict, dict]:
    """Return DSL values, lookup target names, display comments and skipped properties."""
    ident(entity)
    filter_by = f"Id eq {guid(record_id)}" if record_id else None
    order = None if filter_by else "CreatedOn desc"
    rows = env.odata(entity, filter=filter_by, top=1, orderby=order)
    if not rows:
        raise ValueError(f"no record of {entity} on the site: fixture without --from-record")
    response = env.fetch("odata/$metadata", accept="application/xml")  # the .NET Framework sites answer 500 to a JSON accept (S59-T03, 8.2.3)
    if not response.ok:
        raise RuntimeError(f"OData metadata: {response.error}")
    try:
        document = ElementTree.fromstring(response.text)
    except ElementTree.ParseError as e:
        raise ValueError("invalid OData metadata") from e
    types = {item.get("Name"): item for item in document.iter(EDM + "EntityType")}
    if entity not in types:
        raise ValueError(f"no OData metadata for {entity}")
    row = rows[0]
    values, lookups, comments, skipped = {}, {}, {}, {}
    schema = types[entity]
    while schema is not None:
        for nav in schema.findall(EDM + "NavigationProperty"):
            name = nav.attrib["Name"]
            target = nav.attrib["Type"]
            if target.startswith("Collection(") or name in SYSTEM:
                continue
            constraint = nav.find(EDM + "ReferentialConstraint")
            key = constraint.attrib["Property"] if constraint is not None else name + "Id"
            target = target.rsplit(".", 1)[-1]
            lookups[name] = target
            if row.get(key):
                value = guid(row[key])
                values[name] = value
                display = env.odata(target, filter=f"Id eq {value}", top=1)
                if display and display[0].get("Name"):
                    comments[name] = " ".join(str(display[0]["Name"]).split())
        nav_keys = {nav.attrib["Name"] + "Id" for nav in schema.findall(EDM + "NavigationProperty")}
        for constraint in schema.iter(EDM + "ReferentialConstraint"):
            nav_keys.add(constraint.attrib["Property"])
        for prop in schema.findall(EDM + "Property"):
            name = prop.attrib["Name"]
            if name in SYSTEM:
                continue
            for annotation in prop.findall(EDM + "Annotation"):
                term = annotation.get("Term", "").rsplit(".", 1)[-1]
                if term in SKIP_TERMS and annotation.get("Bool") != "false":
                    skipped[name] = SKIP_TERMS[term]
            if name in skipped or name in nav_keys or row.get(name) is None:
                continue
            kind = prop.attrib["Type"]
            value = row[name]
            if kind == "Edm.String":
                value = f"UsrTest_{entity if name.lower().endswith('name') else name}"
            elif kind in {"Edm.Date", "Edm.DateTimeOffset"}:
                value = date.today().isoformat() + value[10:]
            elif isinstance(value, bool):
                value = str(value).lower()
            elif kind == "Edm.Guid":
                value = f'"{new_uid()}"'
            elif kind in NUMERIC:
                number = Decimal(str(value))
                if not number.is_finite():
                    raise ValueError(f"column {name}: the record has a non-finite number")
                value = format(number, "f")
            elif kind != "Edm.TimeOfDay":
                continue
            values[name] = str(value)
        schema = types.get(schema.get("BaseType", "").rsplit(".", 1)[-1])
    return values, lookups, comments, skipped


def record_fixture(env, entity: str, alias: str = "A", record_id: str | None = None) -> str:
    """Print the masked record as a DSL insert block."""
    ident(alias)
    values, _, comments, skipped = masked_record(env, entity, record_id)
    values = {name: value for name, value in values.items() if name not in skipped}
    if not values:
        raise ValueError(f"no writable values in the record of {entity}")
    lines = [f"# {name}: {label}" for name, label in comments.items() if name not in skipped]
    lines += [f"# skipped {name}: {reason}" for name, reason in skipped.items()]
    pairs = ";".join(f"{name}={value}" for name, value in values.items())
    return "\n".join(lines + [f"insert {entity} as {alias} set {pairs}"])
