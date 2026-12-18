"""Cross-record example rules and portable constraints beyond the standalone codecs."""

import subprocess
from copy import deepcopy

import cabinet_rules as rules
from entity import ROOT, canonical, check, decimal_order, fingerprint, record, validate


def graph(app, snapshot, reject):
    name = app["name"]
    other = "01M8Z2F326RMQZTZ6DK2JQADCH"
    if name == "starterCms":
        row = snapshot["menuItems"][0]
        page = snapshot["pages"][0]["id"]
        reject(rules.write, app, "menuItems", {"href": None}, row)
        reject(rules.write, app, "menuItems", {"pageId": page}, row)
        patch = rules.write(app, "menuItems", {"href": None, "pageId": page}, row)
        rules.check_snapshot(app, {**snapshot, "menuItems": [{**row, **patch}]})
    if name == "linktreeInvites":
        invite = snapshot["invites"][0]
        reject(rules.write, app, "invites", {"code": "abcdef", "usedCount": 5})
        reject(rules.write, app, "invites", {"usedCount": 2}, invite)
        rules.write(app, "invites", {"maxUses": 2, "usedCount": 2}, invite)
        reject(rules.write, app, "invites", {"maxUses": 1}, {**invite, "maxUses": 3, "usedCount": 2})
    if name == "restaurantPim":
        reject(rules.write, app, "modifierGroups", {"minSelect": 2})
        drift = deepcopy(app)
        for c in drift["collections"]:
            if c["name"] == "dishes":
                next(f for f in c["fields"] if f["name"] == "currency")["options"].pop()
        check(drift != app and rules.project_currencies(drift) == app, "currency projection")
    if name == "modularCrm":
        wrong = deepcopy(snapshot)
        pipeline = wrong["pipelines"][0]
        pipeline["kind"] = "support"
        reject(rules.check_snapshot, app, wrong)
        pipeline["kind"] = "sales"
        wrong["pipelines"].append({**pipeline, "id": other})
        wrong["pipelineStages"][0]["pipelineId"] = other
        reject(rules.check_snapshot, app, wrong)
        wrong["deals"][0]["pipelineId"] = other
        rules.check_snapshot(app, wrong)
    for c in app["collections"]:
        for f in c["fields"]:
            if f.get("target") != c["name"] or f["type"] != "belongsTo":
                continue
            key = f["foreignKey"]
            row = snapshot[c["name"]][0]
            child = {**row, "id": other, key: row["id"]}
            examples = {**snapshot, c["name"]: [row, child]}
            rules.check_snapshot(app, examples)
            for parent in [row["id"], other, "01M8Z2F326RMQZTZ6DK2JQADCJ"]:
                examples[c["name"]][0] = {**row, key: parent}
                reject(rules.check_snapshot, app, examples)


def model(field):
    return {
        "name": "test",
        "version": 3,
        "collections": [{"name": "samples", "idStrategy": "integer", "fields": [field]}],
    }


def bounds(interop, reject):
    quantity = {"name": "qty", "type": "integer", "minimum": 0, "maximum": 10}
    check(fingerprint(model(quantity)) != fingerprint(model({**quantity, "minimum": 1})), "lost bound")
    invalid = [
        {**quantity, "minimum": 11},
        {**quantity, "default": -1},
        {**quantity, "maximum": False},
        {**quantity, "type": "string"},
        {**quantity, "type": "money", "currency": "USD", "default": 11},
    ]
    for schema, default in [
        ({"type": "integer", "minimum": 2, "maximum": 1}, 1),
        ({"type": "integer", "minimum": 2}, 1),
        ({"type": "string", "minimum": 0}, "1"),
        ({"type": "string", "pattern": "^(a+)+$"}, "a"),
        ({"type": "string", "pattern": "^[0-9]+$"}, "1\n"),
        ({"type": "string", "format": "url"}, "abc"),
        ({"type": "string", "format": "ipv4"}, "999.9.9.9"),
        ({"type": "string", "format": "ipv4", "pattern": "^[0-9]+$"}, "123"),
    ]:
        invalid.append({"type": "json", "schema": schema, "default": default})
    for field in invalid:
        doc = model({"name": "qty", **field})
        reject(validate, doc)
        if interop:
            run = subprocess.run(
                ["node", ROOT / "interop/fingerprint.ts"],
                input=canonical(doc),
                capture_output=True,
                check=False,
            )
            check(run.returncode == 1 and not run.stdout, "TS accepted " + str(field))


def sql(database, engine, conflict, reject):
    price = {"name": "price", "type": "money", "currency": "EUR", "minimum": -2, "maximum": 2}
    exact = {"name": "exactValue", "type": "decimal", "precision": 38, "scale": 3}
    doc = model(price)
    doc["collections"][0]["fields"].append(exact)
    validate(doc)
    with database(doc, engine) as db:
        for n in (-3, 3):
            reject(record, doc, "samples", {"price": n}, "patch")
            conflict(db, f"INSERT INTO samples(price, exact_value) VALUES ({n}, '0.000')")
        if engine == "sqlite":
            conflict(db, "INSERT INTO samples(price, exact_value) VALUES (0.5, '0.000')")
        values = ["-10.000", "-2.500", "0.000", "2.500", "10.000", "9" * 35 + ".998", "9" * 35 + ".999"]
        for i, v in enumerate(reversed(values)):
            row = {"price": 2 if i % 2 else -2, "exactValue": v}
            record(doc, "samples", row, "create")
            db.execute(f"INSERT INTO samples(price, exact_value) VALUES ({row['price']}, '{v}')")
        key = decimal_order(db, exact, engine)
        rows = db.execute(f"SELECT exact_value FROM samples ORDER BY {key}").fetchall()
        check([r[0] for r in rows] == values, "lossy decimal order")
    print("OK", engine, "bounded money and exact 38-digit decimal order")


def rule_contract(reject):
    from entity import Schema

    Schema.check_schema(rules.RULE_SCHEMA.schema)
    check(set(rules.VALUES) == set(rules.RULE_SCHEMA.schema["$defs"]["policy"]["enum"]), "policy drift")
    for schema in rules.VALUES.values():
        Schema.check_schema(schema)
    app = model({"name": "quantity", "type": "integer"})
    app["collections"][0]["fields"].append({"name": "capacity", "type": "integer", "default": 1})
    doc = {
        "models": {"test": {"samples": [{"op": "lte", "left": "quantity", "right": "capacity"}]}},
        "formats": {},
    }
    check(
        rules.write(app, "samples", {"quantity": 1}, document=doc) == {"quantity": 1, "capacity": 1},
        "custom model",
    )
    reject(rules.write, app, "samples", {"quantity": 2}, None, doc)
    reject(rules.bind_rules, app, rules.EXAMPLES)
    for bad in [
        {"op": "lte", "left": "quantity", "right": "missing"},
        {"op": "lte", "left": "quantity", "right": "capacity", "extra": True},
        {"op": "acyclic", "key": "quantity"},
        {"op": "exactlyOne", "keys": ["quantity", "quantity"]},
        {"op": "value", "key": "quantity", "policy": "slug"},
        {"op": "unknown"},
    ]:
        reject(rules.bind_rules, app, {"models": {"test": {"samples": [bad]}}, "formats": {}})
    print("OK standalone rule binding and invalid rule documents")
