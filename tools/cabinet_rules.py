"""Application rules for the five examples. Entity models remain standalone."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from entity import MODEL, Schema, ValidationError, check, load, record, validate
from record_schema import compile_write

# Deliberately conservative publishing policy. Accept ASCII, encoded paths and
# HTTP(S) hosts without userinfo. Local menu links must start at the site root.
WEB = r"https?://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?([/?#][!-~]*)?"
LOCAL = r"/([^/][!-~]*)?"
FORMATS = {
    "url": "^" + WEB + "$",
    "href": "^(" + WEB + "|" + LOCAL + ")$",
    "slug": "^[a-z0-9]+(-[a-z0-9]+)*$",
    "color": "^#([A-Fa-f0-9]{3}|[A-Fa-f0-9]{6})$",
    "email": r"^[A-Za-z0-9_+%-]+(\.[A-Za-z0-9_+%-]+)*@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$",
}


def text_rule(kind):
    return {"type": "string", "pattern": FORMATS[kind], "not": {"pattern": r"[\x00-\x20\x7f\\]"}}


def field_rule(collection, field):
    key = (collection, field["name"])
    kind = field.get("format")
    if key == ("menuItems", "href"):
        kind = "href"
    if kind in FORMATS:
        return text_rule(kind)
    if key == ("profiles", "social"):
        return {"items": {"properties": {"url": text_rule("url")}}}
    if key in {("ingredients", "stock"), ("ingredients", "reorderLevel"), ("products", "weightKg")}:
        return {"pattern": "^[0-9]"}
    if key in {("recipeItems", "quantity"), ("dishes", "portion")}:
        return {"pattern": "^[0-9]", "not": {"pattern": r"^0(\.0+)?$"}}
    return None


def write_contract(app, name, mode):
    """Project the field-local rules for use by the generic write codecs."""
    contract = compile_write(app, name, mode)
    collection = next(c for c in app["collections"] if c["name"] == name)
    for item, field in zip(contract["fields"], collection["fields"], strict=True):
        rule = field_rule(name, field)
        if rule:
            item["schema"] = {"allOf": [item["schema"], {"anyOf": [rule, {"type": "null"}]}]}
    return contract


def check_row(collection, row):
    """Requires an Entity-validated row, including defaults or merged PATCH values."""
    name = collection["name"]
    for field in collection["fields"]:
        rule = field_rule(name, field)
        value = row[field.get("foreignKey", field["name"])]
        if rule and value is not None:
            check(Schema(rule).is_valid(value), f"{name}.{field['name']}: invalid value")
    if name == "menuItems":
        targets = ("href", "pageId", "postId", "categoryId")
        check(sum(row[k] is not None for k in targets) == 1, "menuItems: choose exactly one target")
    if name == "invites":
        check(row["usedCount"] <= row["maxUses"], "invites: usage exceeds limit")
    if name == "modifierGroups":
        check(row["minSelect"] <= row["maxSelect"], "modifierGroups: inverted limits")


def write(app, name, data, current=None):
    """Check a create or patch locally. Validate affected references before commit."""
    mode = "create" if current is None else "patch"
    values = record(app, name, data, mode)
    if current is not None:
        record(app, name, current, "read")
    check_row(next(c for c in app["collections"] if c["name"] == name), {**(current or {}), **values})
    return values


def acyclic(rows, key):
    # One parent per node. Iterative traversal also handles deep imported trees.
    done = set()
    for node in rows:
        path = set()
        while node is not None and node not in done:
            check(node not in path, f"cycle via {key}")
            path.add(node)
            node = rows[node][key]
        done.update(path)


def check_snapshot(app, snapshot):
    """Check full read rows and their referenced closure in the proposed final state."""
    validate(app)
    collections = {c["name"]: c for c in app["collections"]}
    check(isinstance(snapshot, dict) and snapshot.keys() <= collections.keys(), "invalid snapshot")
    tables = {name: {} for name in collections}
    for name, rows in snapshot.items():
        check(isinstance(rows, list), f"{name}: expected rows")
        for row in rows:
            record(app, name, row, "read")
            check_row(collections[name], row)
            check(row["id"] not in tables[name], f"{name}: duplicate ID")
            tables[name][row["id"]] = row
    for name, collection in collections.items():
        rows = tables[name]
        for field in collection["fields"]:
            if "target" not in field:
                continue
            key = field.get("foreignKey", field["name"])
            target = tables[field["target"]]
            for row in rows.values():
                ids = row[key] if field["type"] == "manyToMany" else [row[key]]
                for ref in ids:
                    check(ref is None or ref in target, f"{name}.{key}: missing reference")
            if field["type"] == "belongsTo" and field["target"] == name:
                acyclic(rows, key)
    for deal in tables.get("deals", {}).values():
        pipeline = deal["pipelineId"]
        stage = tables["pipelineStages"][deal["stageId"]]
        check(stage["pipelineId"] == pipeline, "deals: foreign stage")
        check(tables["pipelines"][pipeline]["kind"] == "sales", "deals: expected sales pipeline")
    for name, scope in (("menuItems", "menuId"), ("comments", "postId"), ("chatMessages", "channelId")):
        rows = tables.get(name, {})
        for row in rows.values():
            parent = row["replyToId" if name == "chatMessages" else "parentId"]
            if parent is not None:
                check(rows[parent][scope] == row[scope], f"{name}: parent outside scope")


def project_currencies(app):
    """Expand the settings catalog into every local currency enum before distribution."""
    MODEL.validate(app)
    result = deepcopy(app)
    fields = [(c, f) for c in result["collections"] for f in c["fields"] if f["name"] == "currency"]
    if fields:
        sources = [f for c, f in fields if c.get("singleton")]
        check(len(sources) == 1 and sources[0]["type"] == "enum", "expected one currency catalog")
        for _, field in fields:
            field["options"] = deepcopy(sources[0]["options"])
    validate(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--snapshot", type=Path)
    action.add_argument("--write-contract", nargs=2, metavar=("MODE", "COLLECTION"))
    action.add_argument("--sync-currencies", action="store_true")
    args = parser.parse_args()
    try:
        model = load(args.model)
        if args.write_contract:
            mode, collection = args.write_contract
            print(json.dumps(write_contract(model, collection, mode), indent=2))
        elif args.snapshot:
            check_snapshot(model, load(args.snapshot))
        else:
            projected = project_currencies(model)
            if projected != model:
                args.model.write_text(
                    json.dumps(projected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
    except (ValueError, ValidationError) as error:
        parser.error(str(error))
