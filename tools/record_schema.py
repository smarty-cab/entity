"""Compile a validated Entity collection into closed Draft 2020-12 record schemas."""

from entity import MAX, check, json_contract, validate

# Use the common regular expression subset understood by Rust, JS and Go.
DAY = (
    r"([0-9]{4}-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])"
    r"|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|1[0-9]|2[0-8]))"
    r"|([0-9]{2}(0[48]|[2468][048]|[13579][26])|(0[48]|[2468][048]|[13579][26])00)-02-29)"
)
CLOCK = r"T([01][0-9]|2[0-3]):[0-5][0-9]"
TIME = {"date": "", "datetime": CLOCK, "timestamp": CLOCK + ":[0-5][0-9]Z"}
POSITIVE = {"type": "integer", "minimum": 1, "maximum": MAX}
ULID = {"type": "string", "pattern": "^[0-7][0-9A-HJKMNP-TV-Z]{25}$", "maxLength": 26}


def spec(f, ids):
    tag = f["type"]
    if tag == "belongsTo":
        return ids[f["target"]]
    if tag == "manyToMany":
        return {"type": "array", "uniqueItems": True, "items": ids[f["target"]]}
    if tag == "json":
        return {"allOf": [{"not": {"type": "null"}}, json_contract(f.get("schema", {}))]}
    if tag in ("integer", "money"):
        return {"type": "integer", "minimum": f.get("minimum", -MAX), "maximum": f.get("maximum", MAX)}
    if tag == "boolean":
        return {"type": "boolean"}
    if tag == "enum":
        return {"enum": [opt["value"] for opt in f["options"]]}
    if tag in TIME:
        return {
            "type": "string",
            "pattern": "^" + DAY + TIME[tag] + "$",
            "not": {"pattern": "^0000|[\\r\\n]"},
        }
    if tag == "decimal":
        scale = f["scale"]
        digits = f["precision"] - scale
        whole = "0" if digits == 0 else "(0|[1-9][0-9]{0," + str(digits - 1) + "})"
        frac = r"\.[0-9]{" + str(scale) + "}" if scale else ""
        return {
            "type": "string",
            "pattern": "^-?" + whole + frac + "$",
            "not": {"pattern": r"^-0(\.0+)?$|[\r\n]"},
        }
    check(tag in ("string", "text"), "unsupported type")
    return {
        "type": "string",
        "not": {"pattern": "\u0000"},
        **{k: f[k] for k in ("minLength", "maxLength") if k in f},
    }


def compile_record(app, name):
    validate(app)
    ids = {c["name"]: ULID if c["idStrategy"] == "ulid" else POSITIVE for c in app["collections"]}
    check(name in ids, "unknown collection")
    c = next(c for c in app["collections"] if c["name"] == name)
    props = {"id": ids[name]}
    if c.get("timestamps"):
        for key in ("createdAt", "updatedAt"):
            props[key] = spec({"type": "timestamp"}, ids)
    if c.get("versioned"):
        props["version"] = POSITIVE
    for f in c["fields"]:
        s = spec(f, ids)
        props[f.get("foreignKey", f["name"])] = (
            {"anyOf": [s, {"type": "null"}]} if f.get("nullable") else s
        )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": list(props),
        "properties": props,
        "additionalProperties": False,
    }


def compile_write(app, name, mode):
    """Describe a create or patch payload as data for independent write codecs.

    Each field carries its wire key, the value schema and the create-time fill rule.
    Codecs check the payload and return the explicit values that Python record() returns.
    """
    check(mode in ("create", "patch"), "expected create or patch")
    read = compile_record(app, name)
    c = next(c for c in app["collections"] if c["name"] == name)
    fields = []
    for f in c["fields"]:
        key = f.get("foreignKey", f["name"])
        item = {"key": key, "schema": read["properties"][key]}
        if mode == "create":
            if f.get("required"):
                item["fill"] = "reject"
            elif "default" in f:
                item["fill"] = "default"
                item["default"] = f["default"]
            elif f["type"] == "manyToMany":
                item["fill"] = "default"
                item["default"] = []
            elif f.get("nullable"):
                item["fill"] = "default"
                item["default"] = None
            else:
                item["fill"] = "reject"
        fields.append(item)
    return {"mode": mode, "collection": name, "fields": fields}
