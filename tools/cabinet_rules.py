"""Portable, optional application rules over a validated Entity model."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from entity import (
    MODEL,
    ROOT,
    Schema,
    ValidationError,
    check,
    load,
    portable,
    record,
    validate,
)
from record_schema import compile_write

RULE_SCHEMA = Schema(load(ROOT / "rules/rules.schema.json"))
VALUES = load(ROOT / "rules/values.json")
EXAMPLES = load(ROOT / "examples/v3/cabinets/rules.json")


def bind_rules(app, document=EXAMPLES):
    """Resolve every rule for this application before processing any input."""
    portable(document)
    RULE_SCHEMA.validate(document)
    check(app["name"] in document["models"], "missing rules for model")
    rules = document["models"][app["name"]]
    fields = {
        c["name"]: {f.get("foreignKey", f["name"]): f for f in c["fields"]} for c in app["collections"]
    }
    check(rules.keys() <= fields.keys(), "unknown collection in rules")
    result = {}
    for name, local in fields.items():
        ops = list(rules.get(name, []))
        for key, field in local.items():
            if field.get("format") in document["formats"]:
                ops.append({"op": "value", "key": key, "policy": document["formats"][field["format"]]})
        for rule in ops:
            op = rule["op"]
            if op == "exactlyOne":
                check(set(rule["keys"]) <= local.keys(), "unknown exclusive field")
                continue
            if op == "lte":
                for k in ("left", "right"):
                    f = local.get(rule[k], {})
                    check(
                        f.get("type") == "integer" and not f.get("nullable"),
                        "expected non-null integer",
                    )
                continue
            field = local.get(rule["key"])
            check(field, "unknown rule key")
            if op == "value":
                expected = "decimal" if rule["policy"].endswith("Decimal") else "string"
                if "eachProperty" in rule:
                    schema = field.get("schema", {})
                    items = schema.get("items", {})
                    check(
                        schema.get("type") == "array" and items.get("type") == "object",
                        "expected array of objects",
                    )
                    field = items.get("properties", {}).get(rule["eachProperty"], {})
                check(field.get("type") == expected, "incompatible value policy")
                continue
            check(field["type"] == "belongsTo", "expected belongsTo key")
            remote = fields[field["target"]]
            if op == "acyclic":
                check(field["target"] == name, "expected self-reference")
            elif op == "same":
                left, right = local.get(rule["local"], {}), remote.get(rule["remote"], {})
                check(
                    left.get("type") == right.get("type") == "belongsTo"
                    and left["target"] == right["target"],
                    "expected references to the same collection",
                )
            elif op == "targetIs":
                options = remote.get(rule["remote"], {}).get("options", [])
                check(any(o["value"] == rule["value"] for o in options), "unknown target option")
        result[name] = ops
    return result


def field_rule(rule):
    schema = VALUES[rule["policy"]]
    if "eachProperty" in rule:
        return {"items": {"properties": {rule["eachProperty"]: schema}}}
    return schema


def write_contract(app, name, mode, document=EXAMPLES):
    """Export only stateless field checks for the generic codecs."""
    contract = compile_write(app, name, mode)
    by_key = {item["key"]: item for item in contract["fields"]}
    for rule in bind_rules(app, document)[name]:
        if rule["op"] == "value":
            item = by_key[rule["key"]]
            item["schema"] = {
                "allOf": [item["schema"], {"anyOf": [field_rule(rule), {"type": "null"}]}]
            }
    return contract


def check_row(ops, row):
    for rule in ops:
        op = rule["op"]
        if op == "value":
            v = row[rule["key"]]
            check(v is None or Schema(field_rule(rule)).is_valid(v), f"invalid value for {rule['key']}")
        elif op == "exactlyOne":
            check(sum(row[k] is not None for k in rule["keys"]) == 1, "choose exactly one target")
        elif op == "lte":
            check(row[rule["left"]] <= row[rule["right"]], "inverted limits")


def write(app, name, data, current=None, document=EXAMPLES):
    """Check local rules. The caller must also check the final graph before committing."""
    mode = "create" if current is None else "patch"
    values = record(app, name, data, mode)
    if current is not None:
        record(app, name, current, "read")
    check_row(bind_rules(app, document)[name], {**(current or {}), **values})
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


def check_snapshot(app, snapshot, document=EXAMPLES):
    """Check full read rows and their referenced closure in the proposed final state."""
    validate(app)
    rules = bind_rules(app, document)
    collections = {c["name"]: c for c in app["collections"]}
    check(isinstance(snapshot, dict) and snapshot.keys() <= collections.keys(), "invalid snapshot")
    tables = {name: {} for name in collections}
    for name, rows in snapshot.items():
        check(isinstance(rows, list), f"{name}: expected rows")
        for row in rows:
            record(app, name, row, "read")
            check_row(rules[name], row)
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
            for rule in rules[name]:
                if rule.get("key") != key:
                    continue
                if rule["op"] == "acyclic":
                    acyclic(rows, key)
                elif rule["op"] in ("targetIs", "same"):
                    for row in rows.values():
                        if row[key] is None:
                            continue
                        expected = row[rule["local"]] if rule["op"] == "same" else rule["value"]
                        check(
                            target[row[key]][rule["remote"]] == expected,
                            f"{name}.{key}: wrong target scope",
                        )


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
    parser.add_argument("--rules", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--snapshot", type=Path)
    action.add_argument("--write-contract", nargs=2, metavar=("MODE", "COLLECTION"))
    action.add_argument("--sync-currencies", action="store_true")
    args = parser.parse_args()
    try:
        model = load(args.model)
        document = load(args.rules) if args.rules else EXAMPLES
        if args.write_contract:
            mode, collection = args.write_contract
            print(json.dumps(write_contract(model, collection, mode, document), indent=2))
        elif args.snapshot:
            check_snapshot(model, load(args.snapshot), document)
        else:
            projected = project_currencies(model)
            if projected != model:
                args.model.write_text(
                    json.dumps(projected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
    except (ValueError, ValidationError) as error:
        parser.error(str(error))
