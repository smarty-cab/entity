"""Offline reference reader and SQL projection for Entity v3."""

import argparse
import datetime
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator as Schema
from jsonschema import SchemaError, ValidationError

ROOT = Path(__file__).resolve().parents[1]
MAX = 2**53 - 1


def check(condition, message):
    if not condition:
        raise ValueError(message)


def distinct(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, f"duplicate key: {key}")
        result[key] = value
    return result


def integer_literal(raw):
    check(raw != "-0", "negative zero")
    return int(raw)


def parse(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(
        raw,
        object_pairs_hook=distinct,
        parse_int=integer_literal,
        parse_constant=lambda x: check(False, x),
    )


def load(path):
    # Fixtures contain invalid numbers by design. At contract boundaries use portable().
    return parse(Path(path).read_bytes())


def portable(obj):
    """The lossless v3 JSON subset, including keys, defaults and nested documents."""
    if isinstance(obj, dict):
        for key, v in obj.items():
            check(type(key) is str, "expected string key")
            portable(key)
            portable(v)
    elif isinstance(obj, list):
        for v in obj:
            portable(v)
    elif isinstance(obj, str):
        check(not re.search(r"[\ud800-\udfff]", obj), "unpaired Unicode surrogate")
    elif obj is not None and type(obj) is not bool:
        check(type(obj) is int and abs(obj) <= MAX, "expected safe JSON integer literal")


def canonical(obj):
    portable(obj)
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


REGISTRY = load(ROOT / "v3/field-types.json")
JSON_LIMITS = load(ROOT / "v3/json-constraints.json")
MODEL = Schema(load(ROOT / "v3/application.schema.json"))


def snake(name):
    return re.sub("[A-Z]", lambda m: "_" + m[0].lower(), name)


def reserve(used, name):
    check(
        re.fullmatch("[a-z][a-zA-Z0-9]{0,39}", name) and len(snake(name)) <= 63,
        f"invalid or overlong name: {name}",
    )
    check(snake(name) not in {"oid", "rowid"}, f"reserved SQL identifier: {name}")
    check(name.lower() not in used, f"name collision: {name}")
    used.add(name.lower())


def subschema(s):
    # Closed subset. Never dereference input, including during validation.
    allowed = {
        "type",
        "items",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "pattern",
        "format",
    }
    check(isinstance(s, dict) and set(s) <= allowed, "unsupported JSON schema keyword")
    if "minimum" in s or "maximum" in s:
        check(s.get("type") == "integer", "JSON bounds require integer")
        check(all(type(s[k]) is int for k in ("minimum", "maximum") if k in s), "invalid JSON bound")
        check(s.get("minimum", -MAX) <= s.get("maximum", MAX), "inverted JSON bounds")
    if "pattern" in s or "format" in s:
        check(s.get("type") == "string", "JSON string constraint requires string")
        check("pattern" not in s or "format" not in s, "choose one JSON string constraint")
        if "pattern" in s:
            check(s["pattern"] in JSON_LIMITS["patterns"], "unsupported JSON pattern")
        else:
            check(
                isinstance(s["format"], str) and s["format"] in JSON_LIMITS["formats"],
                "unsupported JSON format",
            )
    check(isinstance(s.get("properties", {}), dict), "invalid JSON properties")
    for child in s.get("properties", {}).values():
        subschema(child)
    if "items" in s:
        subschema(s["items"])
    if "additionalProperties" in s:
        check(type(s["additionalProperties"]) is bool, "expected boolean additionalProperties")


def json_contract(s):
    """Lower format assertions to portable checks. Do not rewrite enum data or property names."""
    out = dict(s)
    if "items" in s:
        out["items"] = json_contract(s["items"])
    if "properties" in s:
        out["properties"] = {k: json_contract(v) for k, v in s["properties"].items()}
    if "format" in s:
        out["pattern"] = JSON_LIMITS["formats"][out.pop("format")]
    if "pattern" in out:
        # Some engines allow a final newline before the $ anchor.
        out["not"] = {"pattern": r"[\r\n]"}
    return out


def value(f, v):
    """Check a single scalar or document. Return its SQL parameter."""
    portable(v)
    t = f["type"]
    if v is None:
        check(f.get("nullable"), "unexpected null")
        return None
    if t == "json":
        Schema(json_contract(f.get("schema", {}))).validate(v)
        return canonical(v).decode("utf-8")
    if t == "ulid":
        check(isinstance(v, str) and re.fullmatch("[0-7][0-9A-HJKMNP-TV-Z]{25}", v), "invalid ULID")
        return v
    if t == "boolean":
        check(type(v) is bool, "expected boolean")
        return int(v)
    if t in ("integer", "money"):
        check(type(v) is int and abs(v) <= MAX, "expected safe integer")
        check(f.get("minimum", -MAX) <= v <= f.get("maximum", MAX), "integer outside bounds")
        return v
    check(isinstance(v, str) and "\0" not in v, "expected text")
    if t == "enum":
        check(v in [o["value"] for o in f["options"]], "unknown option")
    elif t == "decimal":
        scale = f["scale"]
        frac = rf"\.[0-9]{{{scale}}}" if scale else ""
        check(re.fullmatch(r"-?(0|[1-9][0-9]*)" + frac, v), "decimal syntax")
        whole = v.lstrip("-").split(".")[0].lstrip("0")
        check(len(whole) <= f["precision"] - scale, "decimal overflow")
        check(not re.fullmatch(r"-0(\.0+)?", v), "negative zero")
    elif t in ("date", "datetime", "timestamp"):
        suffix = {"date": "", "datetime": "T%H:%M", "timestamp": "T%H:%M:%SZ"}[t]
        dt = datetime.datetime.strptime(v, "%Y-%m-%d" + suffix)
        check(dt.date().isoformat() + dt.strftime(suffix) == v, "noncanonical time")
    else:
        check(t in ("string", "text"), "unsupported scalar type")
        check(f.get("minLength", 0) <= len(v) <= f.get("maxLength", len(v)), "text length")
    return v


def validate(app):
    portable(app)
    MODEL.validate(app)
    reserved = {"prototype", "constructor"}
    names = reserved.copy()
    for c in app["collections"]:
        reserve(names, c["name"])
        check(not snake(c["name"]).startswith(("pg_", "sqlite_", "entity_idx_")), "reserved table")
    targets = {c["name"] for c in app["collections"]}
    for c in app["collections"]:
        used = reserved | {"id", "version", "createdat", "updatedat"}
        fields = {f["name"]: f for f in c["fields"]}
        for f in c["fields"]:
            reserve(used, f["name"])
            t = f["type"]
            if "target" in f:
                check(f["target"] in targets, "unknown target")
            if t == "belongsTo":
                reserve(used, f["foreignKey"])
                check(f["onDelete"] != "setNull" or f.get("nullable"), "setNull requires nullable")
            if t == "manyToMany":
                reserve(names, f["through"])
                check(
                    not snake(f["through"]).startswith(("pg_", "sqlite_", "entity_idx_")),
                    "reserved table",
                )
            if "format" in f:
                check(t in REGISTRY["formats"][f["format"]]["types"], "incompatible format")
            if t == "enum":
                options = {o["value"] for o in f["options"]}
                check(
                    len(options) == len(f["options"]) and all("\0" not in x for x in options),
                    "duplicate or invalid enum option",
                )
            if "currencyField" in f:
                currency = fields.get(f["currencyField"], {})
                check(
                    currency.get("type") == "enum"
                    and not currency.get("nullable")
                    and (currency.get("required") or "default" in currency)
                    and all(re.fullmatch("[A-Z]{3}", o["value"]) for o in currency["options"]),
                    "invalid currency field",
                )
            if "currency" in f:
                check(re.fullmatch("[A-Z]{3}", f["currency"]), "invalid currency")
            if t in ("integer", "money"):
                check(f.get("minimum", -MAX) <= f.get("maximum", MAX), "inverted bounds")
            if t == "decimal":
                check(f["scale"] <= f["precision"], "scale exceeds precision")
            if "maxLength" in f:
                check(f.get("minLength", 0) <= f["maxLength"], "impossible length")
            if t == "json":
                check(not f.get("unique"), "JSON uniqueness is not portable")
            if "schema" in f:
                # Reject untrusted expressions before a meta-validator can compile them.
                subschema(f["schema"])
                try:
                    Schema.check_schema(f["schema"])
                except SchemaError as e:
                    raise ValueError(f"invalid schema for {c['name']}.{f['name']}: {e.message}") from e
            if "default" in f:
                value(f, f["default"])
        indexed = {(f["name"],) for f in c["fields"] if f.get("unique")}
        for idx in c.get("indexes", []):
            keys = tuple(idx["fields"])
            check(keys not in indexed, f"duplicate index on {c['name']}: {keys}")
            indexed.add(keys)
            for key in idx["fields"]:
                check(
                    key in fields and fields[key]["type"] not in ("manyToMany", "json"),
                    "invalid index field",
                )


def record(app, collection, data, mode):
    """Check wire shape before database constraints. Return explicit values for the write."""
    portable(data)
    check(mode in ("create", "patch", "read"), "expected create, patch or read")
    collections = {c["name"]: c for c in app["collections"]}
    check(collection in collections and type(data) is dict, "unknown collection or non-object record")
    c = collections[collection]

    def identifier(target, v):
        strategy = collections[target]["idStrategy"]
        value({"type": strategy}, v)
        if strategy == "integer":
            check(v > 0, "expected positive ID")

    pending = dict(data)
    result = {}
    if mode == "read":
        identifier(collection, pending.pop("id", None))
        if c.get("versioned"):
            version = pending.pop("version", None)
            value({"type": "integer"}, version)
            check(version > 0, "invalid version")
        if c.get("timestamps"):
            for key in ("createdAt", "updatedAt"):
                value({"type": "timestamp"}, pending.pop(key, None))
    for f in c["fields"]:
        name = f.get("foreignKey", f["name"])
        t = f["type"]
        if name in pending:
            v = pending.pop(name)
        elif mode == "patch":
            continue
        elif mode == "read" or f.get("required"):
            raise ValueError(f"missing field: {name}")
        elif "default" in f:
            v = f["default"]
        elif t == "manyToMany":
            v = []
        elif f.get("nullable"):
            v = None
        else:
            raise ValueError(f"missing field without default: {name}")
        if t == "manyToMany":
            check(type(v) is list, f"expected array: {name}")
            for item in v:
                identifier(f["target"], item)
            check(len(set(v)) == len(v), f"duplicate ID: {name}")
        elif t == "belongsTo" and v is not None:
            identifier(f["target"], v)
        else:
            value(f, v)
        result[name] = v
    check(not pending, f"unknown or system fields: {list(pending)}")
    return data if mode == "read" else result


def normalized(app):
    """Normalize only Entity-owned nodes. Preserve schema and default data verbatim."""
    from copy import deepcopy

    validate(app)
    doc = deepcopy(app)
    doc.pop("$schema", None)
    for c in doc["collections"]:
        c.pop("title", None)
        for key in ("timestamps", "versioned", "singleton", "indexes"):
            if not c.get(key):
                c.pop(key, None)
        for index in c.get("indexes", []):
            if not index.get("unique"):
                index.pop("unique", None)
        if "indexes" in c:
            c["indexes"].sort(key=lambda index: index["fields"])
        for f in c["fields"]:
            f.pop("title", None)
            if "options" in f:
                f["options"].sort(key=lambda o: o["value"])
            for key in ("required", "nullable", "unique", "minLength"):
                if not f.get(key):
                    f.pop(key, None)
            for option in f.get("options", []):
                option.pop("label", None)
        c["fields"].sort(key=lambda f: f["name"])
    doc["collections"].sort(key=lambda c: c["name"])
    return doc


def fingerprint(app):
    return "3:" + digest(normalized(app))


def column(f):
    return snake(f.get("foreignKey", f["name"]))


def decimal_order(db, field, engine):
    """Exact SQL sort expression for a validated decimal field. Append ASC/DESC as needed."""
    check(field["type"] == "decimal", "expected decimal field")
    reserve(set(), field["name"])
    key = '"' + snake(field["name"]) + '"'
    if engine == "postgres":
        return f"CAST({key} AS NUMERIC)"
    check(engine == "sqlite", "unsupported engine")

    def compare(a, b):
        left, right = Decimal(a), Decimal(b)
        return (left > right) - (left < right)

    db.create_collation("entity_decimal", compare)
    return f"{key} COLLATE entity_decimal"


def literal(v):
    if v is None:
        return "NULL"
    return "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)


def indexes(c):
    fields = {f["name"]: f for f in c["fields"]}
    table = snake(c["name"])
    if c.get("singleton"):
        name = "entity_idx_" + digest([table, [], True])[:24]
        yield name, f'CREATE UNIQUE INDEX "{name}" ON "{table}" ((1));'
    for idx in c.get("indexes", []):
        cols = [column(fields[k]) for k in idx["fields"]]
        unique = idx.get("unique", False)
        name = "entity_idx_" + digest([table, cols, unique])[:24]
        keys = ", ".join(f'"{k}"' for k in cols)
        prefix = "UNIQUE " if unique else ""
        yield name, f'CREATE {prefix}INDEX "{name}" ON "{table}" ({keys});'


def projection(app, engine):
    validate(app)
    check(engine in ("postgres", "sqlite"), "unsupported database engine")
    pg = engine == "postgres"
    types = REGISTRY["types"]
    number = types["integer"][engine]
    keys = {c["name"]: number if c["idStrategy"] == "integer" else "TEXT" for c in app["collections"]}

    def reference_check(key, target):
        # SQLite foreign key enforcement is connection-local. Check the ID domain independently.
        if pg or keys[target] != number:
            return ""
        return f" CHECK ({key} IS NULL OR (typeof({key}) = 'integer' AND {key} BETWEEN 1 AND {MAX}))"

    tables, columns, constraints, joins, indices = {}, {}, {}, {}, {}
    for c in app["collections"]:
        name = c["name"]
        table = '"' + snake(name) + '"'
        pk = "TEXT PRIMARY KEY NOT NULL"
        if c["idStrategy"] == "integer":
            pk = (
                "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
                if pg
                else "INTEGER PRIMARY KEY AUTOINCREMENT"
            )
            pk += f" CHECK (id BETWEEN 1 AND {MAX})"
        cols = ["id " + pk]
        for f in c["fields"]:
            t = f["type"]
            key = '"' + column(f) + '"'
            sql_type = types[t][engine]
            if t == "manyToMany":
                target = f["target"]
                joins[f["through"]] = (
                    f'CREATE TABLE "{snake(f["through"])}" (\n'
                    f"  source_id {keys[name]} NOT NULL{reference_check('source_id', name)}"
                    f" REFERENCES {table}(id) ON DELETE CASCADE,\n"
                    f"  target_id {keys[target]} NOT NULL{reference_check('target_id', target)}"
                    f' REFERENCES "{snake(target)}"(id) ON DELETE CASCADE,\n'
                    "  PRIMARY KEY (source_id, target_id)\n);"
                )
                continue
            if t == "belongsTo":
                sql_type = keys[f["target"]]
                action = {"setNull": "SET NULL", "cascade": "CASCADE", "restrict": "RESTRICT"}[
                    f["onDelete"]
                ]
                ref = f'REFERENCES "{snake(f["target"])}"(id) ON DELETE {action}'
                if pg:
                    constraints[name, f["name"]] = f"ALTER TABLE {table} ADD FOREIGN KEY ({key}) {ref};"
            col = f"{key} {sql_type}"
            if not f.get("nullable"):
                col += " NOT NULL"
            if "default" in f:
                col += " DEFAULT " + literal(value(f, f["default"]))
            if f.get("unique"):
                col += " UNIQUE"
            if t == "boolean":
                col += f" CHECK ({key} IN (0,1))"
            if t in ("integer", "money"):
                low, high = f.get("minimum", -MAX), f.get("maximum", MAX)
                col += f" CHECK ({key} BETWEEN {low} AND {high})"
                if not pg:
                    col += f" CHECK ({key} IS NULL OR typeof({key}) = 'integer')"
            if t == "enum":
                opts = ", ".join(
                    literal(o["value"]) for o in sorted(f["options"], key=lambda o: o["value"])
                )
                col += f" CHECK ({key} IN ({opts}))"
            if t == "belongsTo" and not pg:
                col += reference_check(key, f["target"]) + " " + ref
            columns[name, f["name"]] = col
            cols.append(col)
        if c.get("timestamps"):
            cols.extend(["created_at TEXT NOT NULL", "updated_at TEXT NOT NULL"])
        if c.get("versioned"):
            cols.append(f"version {number} NOT NULL DEFAULT 1 CHECK (version BETWEEN 1 AND {MAX})")
            if not pg:
                cols[-1] += " CHECK (typeof(version) = 'integer')"
        tables[name] = f"CREATE TABLE {table} (\n  " + ",\n  ".join(cols) + "\n);"
        indices.update(indexes(c))
    return {
        "tables": tables,
        "columns": columns,
        "constraints": constraints,
        "joins": joins,
        "indices": indices,
    }


def ddl(app, engine):
    sql = projection(app, engine)
    out = [] if engine == "postgres" else ["PRAGMA foreign_keys = ON;"]
    for group in ("tables", "constraints", "joins", "indices"):
        out.extend(sql[group].values())
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--record-schema", metavar="COLLECTION")
    action.add_argument("--fingerprint", action="store_true")
    action.add_argument("--sql", choices=["sqlite", "postgres"])
    action.add_argument("--record", nargs=3, metavar=("MODE", "COLLECTION", "FILE"))
    args = parser.parse_args()
    try:
        app = load(args.model)
        if args.record_schema:
            from record_schema import compile_record

            print(json.dumps(compile_record(app, args.record_schema), ensure_ascii=False, indent=2))
        elif args.fingerprint:
            print(fingerprint(app))
        elif args.sql:
            print(ddl(app, args.sql), end="")
        else:
            validate(app)
            if args.record:
                mode, name, path = args.record
                check(mode in ("create", "patch", "read"), "expected create, patch or read")
                print(json.dumps(record(app, name, load(path), mode), ensure_ascii=False))
            else:
                print("OK")
    except (ValueError, ValidationError, SchemaError, OSError) as e:
        parser.error(str(e))
