"""Standalone conformance checks. No builder, starter or network at run time."""

import argparse
import hashlib
import itertools
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import cabinet_rules
import changeset
import test_cabinets
import test_concurrency
import test_migrations
import test_portability
from entity import (
    MODEL,
    REGISTRY,
    ROOT,
    Schema,
    ValidationError,
    canonical,
    check,
    ddl,
    load,
    normalized,
    parse,
    record,
    validate,
    value,
)
from entity import fingerprint as fingerprint_v3
from record_schema import compile_record, compile_write

V2 = ROOT / "v2/conformance"
V3 = ROOT / "v3/conformance"
CMS = load(ROOT / "examples/v3/cms.json")
SALES = load(ROOT / "examples/v3/crm-pim.json")
MODEL3 = load(V3 / "model.json")
RECORDS = load(V3 / "records.json")


def reject(fn, *args):
    try:
        fn(*args)
    except (ValidationError, ValueError):
        return
    raise AssertionError(f"accepted invalid input {args}")


def fingerprint(model, algorithm):
    def normalize(v):
        if isinstance(v, list):
            return [normalize(x) for x in v]
        if isinstance(v, dict):
            return {k: normalize(x) for k, x in v.items() if not (k == "required" and x is False)}
        return v

    doc = normalize(model)
    if algorithm == 2 and doc.get("$schema") == "urn:smarty-cab:entity:2":
        del doc["$schema"]
    data = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def v2():
    path = ROOT / "v2/application.schema.json"
    check(
        hashlib.sha256(path.read_bytes()).hexdigest()
        == "019fa599981f336917c832d3edacd4809d41b91dd89061de10e66dad498df1af",
        "v2 changed",
    )
    schema = Schema(load(path))
    for p in (V2 / "valid").glob("*.json"):
        schema.validate(load(p))
    for p in (V2 / "invalid").glob("*.json"):
        reject(schema.validate, load(p))
    data = load(V2 / "fingerprint-entity2.json")
    for case in data["fingerprints"]:
        model = data["models"][case["model"]]
        check(fingerprint(model, case["algorithm"]) == case["hex"], case)
    uri = "urn:smarty-cab:entity:2"
    for case in data["matches"]:
        model = data["models"][case["model"]]
        forms = [model]
        if model.get("$schema", uri) == uri:
            forms = [
                dict(model, **{"$schema": uri}),
                {k: v for k, v in model.items() if k != "$schema"},
            ]
        saved = case["saved"]
        match = saved.removeprefix("2:") in [fingerprint(m, 1) for m in forms]
        check(match == case["match"], case)
    for t, cases in load(V2 / "entity2-values.json").items():
        if t == "note":
            continue
        field = {"type": t, "options": cases.get("options")}
        for wire, sql, back in cases["valid"]:
            check(value(field, wire) == sql and wire == back, t)
        for wire in cases["invalid"]:
            reject(value, field, wire)


def models():
    Schema(load(ROOT / "v1/application.schema.json")).validate(load(ROOT / "examples/catalog.json"))
    v2()
    Schema.check_schema(MODEL.schema)
    field = MODEL.schema["$defs"]["field"]
    check(set(field["properties"]["type"]["enum"]) == set(REGISTRY["types"]), "type drift")
    formats = next(
        c["then"]["properties"]["format"]
        for c in field["allOf"]
        if "format" in c.get("then", {}).get("properties", {})
    )
    check(set(formats["enum"]) == set(REGISTRY["formats"]), "format drift")
    for app in (CMS, SALES, MODEL3):
        validate(app)
    for f in load(V3 / "invalid-fields.json"):
        doc = deepcopy(MODEL3)
        doc["collections"][0]["fields"] = [f]
        reject(validate, doc)
    for row in load(V3 / "values.json"):
        for v, expected in row["valid"]:
            check(value(row["field"], v) == expected, row)
        for v in row["invalid"]:
            reject(value, row["field"], v)
    created = record(CMS, "posts", load(ROOT / "examples/v3/post.create.json"), "create")
    check(
        created["tags"] == [] and created["status"] == "draft" and created["categoryId"] is None,
        "create",
    )
    check(record(CMS, "posts", {"categoryId": None}, "patch") == {"categoryId": None}, "patch")
    for data in [
        {"categoryId": 1},
        {"category": None},
        {"tags": [1]},
        {"title": ""},
        {"version": 1},
        {"title": None},
        {"seo": {"noindex": True}},
        {"tags": [None]},
    ]:
        reject(record, CMS, "posts", data, "patch")
    reject(record, SALES, "contacts", {"companyId": 0}, "patch")
    reject(record, CMS, "posts", {"title": "T"}, "create")
    for engine in ("postgres", "sqlite"):
        check(ddl(CMS, engine) == (V3 / f"cms.{engine}.sql").read_text(), "DDL drift " + engine)
    print("OK v1, frozen v2, v3 models, values and DDL")


@contextmanager
def database(app, engine):
    if engine == "sqlite":
        db = sqlite3.connect(":memory:")
        db.executescript(ddl(app, engine))
        db.execute("BEGIN")
    else:
        import psycopg

        db = psycopg.connect(os.environ["ENTITY_TEST_DSN"])
        schema = "entity_test_" + uuid.uuid4().hex
        db.execute("CREATE SCHEMA " + schema)
        db.execute("SET LOCAL search_path TO " + schema)
        db.execute(ddl(app, engine))
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def conflict(db, sql):
    errors = (sqlite3.IntegrityError,)
    if not isinstance(db, sqlite3.Connection):
        import psycopg

        errors = (psycopg.IntegrityError,)
    db.execute("SAVEPOINT expected_failure")
    try:
        db.execute(sql)
    except errors:
        db.execute("ROLLBACK TO SAVEPOINT expected_failure")
        db.execute("RELEASE SAVEPOINT expected_failure")
        return
    raise AssertionError("missing constraint: " + sql)


def constraints(engine):
    stamp = "'2026-12-04T10:00:00Z'"
    a = "'01M8Z2F326RMQZTZ6DK2JQADCG'"
    b = "'01M8Z2F326RMQZTZ6DK2JQADCH'"
    with database(CMS, engine) as db:
        db.execute(f"INSERT INTO settings(id,site_name,home_url) VALUES ({a},'A','/')")
        conflict(db, f"INSERT INTO settings(id,site_name,home_url) VALUES ({b},'B','/b')")
        db.execute(f"INSERT INTO categories VALUES ({a},'A','a',{stamp},{stamp})")
        db.execute(f"INSERT INTO tags VALUES ({a},'tag',{stamp},{stamp})")
        db.execute(
            f"INSERT INTO posts(id,title,slug,category_id,created_at,updated_at) "
            f"VALUES ({a},'A','a',{a},{stamp},{stamp})"
        )
        db.execute(f"INSERT INTO comments VALUES ({a},{a},'comment',{stamp},{stamp})")
        db.execute(f"INSERT INTO post_tags VALUES ({a},{a})")
        conflict(db, f"INSERT INTO post_tags VALUES ({a},{a})")
        check(
            db.execute("SELECT status,featured,version FROM posts").fetchone() == ("draft", 0, 1),
            "defaults",
        )
        update = "UPDATE posts SET version=version+1 WHERE version=1"
        check(db.execute(update).rowcount == 1 and db.execute(update).rowcount == 0, "stale write")
        db.execute("DELETE FROM categories")
        check(db.execute("SELECT category_id FROM posts").fetchone() == (None,), "setNull")
        db.execute("DELETE FROM posts")
        for table in ("comments", "post_tags"):
            check(db.execute("SELECT * FROM " + table).fetchone() is None, "cascade")
    with database(SALES, engine) as db:
        db.execute("INSERT INTO companies(name) VALUES ('Acme')")
        db.execute(f"INSERT INTO contacts VALUES ({a},1,'a@example.org')")
        conflict(db, f"INSERT INTO contacts VALUES ({b},1,'a@example.org')")
        conflict(db, "DELETE FROM companies")
    print("OK", engine, "constraints and version check")


def run_adapter(cmd, raw, valid, phase="before", schema=None, expected=None):
    env = {k: v for k, v in os.environ.items() if k not in ("ENTITY_TEST_DSN", "ENTITY_RECORD_SCHEMA")}
    env["ENTITY_EXCHANGE_PHASE"] = phase
    if schema:
        env["ENTITY_RECORD_SCHEMA"] = str(schema)
    proc = subprocess.run(
        cmd,
        check=False,
        input=raw,
        capture_output=True,
        timeout=15,
        env=env,
    )
    if not valid:
        check(proc.returncode == 1, f"{cmd}: expected rejection of {raw!r}, got {proc.returncode}")
        return
    check(proc.returncode == 0, proc.stderr)
    result = parse(proc.stdout)
    want = parse(raw) if expected is None else expected
    check(canonical(result) == canonical(want), f"wire drift: {cmd}: {result!r} != {want!r}")
    return result


def read_wire(raw):
    return record(MODEL3, "forms", parse(raw), "read")


def wire_tests(adapters):
    wire = load(V3 / "wire.json")
    for valid in (True, False):
        key = "valid" if valid else "invalid"
        cases = [json.dumps(row).encode() for row in RECORDS[key]]
        cases.extend(raw.encode() for raw in wire[key])
        if not valid:
            cases.append(wire["valid"][0].encode().replace(b"ok", b"\xff"))
        for raw in cases:
            if valid:
                read_wire(raw)
            else:
                reject(read_wire, raw)
            for cmd in adapters:
                run_adapter(cmd, raw, valid)
    print("OK raw wire literals, key uniqueness, Unicode and numeric limits")


def exchange(engine, adapters):
    field = MODEL3["collections"][0]["fields"][1]
    change = load(V3 / "rename.json")
    target = load(V3 / "renamed.json")
    pairs = itertools.permutations(adapters, 2)
    if len(adapters) <= 1:
        codec = adapters[0] if adapters else None
        pairs = [(codec, codec)]
    for writer, reader in pairs:
        with database(MODEL3, engine) as db:
            changeset.bind(db, MODEL3)
            for row in RECORDS["valid"]:
                src = run_adapter(writer, canonical(row), True) if writer else row
                params = src["id"], src["version"], src["title"], value(field, src["fieldsJson"])
                marks = ",".join(["?" if engine == "sqlite" else "%s"] * 4)
                db.execute(f"INSERT INTO forms(id,version,title,fields_json) VALUES ({marks})", params)
            receipt = changeset.apply(db, change)
            check(
                receipt["revision"] == 1
                and receipt["currentFingerprint"] == fingerprint_v3(target)
                and not receipt["replayed"],
                "wrong receipt",
            )
            check(changeset.apply(db, change) == {**receipt, "replayed": True}, "failed retry")
            check(
                parse(db.execute("SELECT model FROM _entity_state").fetchone()[0]) == target,
                "model drift",
            )
            rows = db.execute("SELECT id,version,caption,fields_json FROM forms ORDER BY id").fetchall()
            for expected, (pk, version, caption, fields) in zip(RECORDS["valid"], rows, strict=True):
                wire = {"id": pk, "version": version, "caption": caption, "fieldsJson": parse(fields)}
                record(target, "forms", wire, "read")
                reject(record, target, "forms", expected, "read")
                migrated = dict(expected)
                migrated["caption"] = migrated.pop("title")
                check(wire == migrated, "migration lost data")
                if reader:
                    run_adapter(reader, canonical(wire), True, "after")
                    run_adapter(reader, canonical(expected), False, "after")
                    run_adapter(reader, canonical({**expected, "caption": caption}), False, "after")
    print("OK", engine, "model, SQL and wire rename,", len(adapters), "external codecs")


def check_changes(engine):
    delta = load(V3 / "rename.json")
    with database(MODEL3, engine) as db:
        changeset.bind(db, MODEL3)
        for bad in (
            {"baseRevision": 1},
            {"fromFingerprint": "3:" + "f" * 64},
            {"toFingerprint": "3:" + "e" * 64},
            {"operations": [{"operation": "dropCollection", "collection": "forms"}]},
            {
                "operations": [
                    {
                        "operation": "addField",
                        "collection": "forms",
                        "field": {"type": "text", "name": "lost"},
                    }
                ]
            },
        ):
            reject(changeset.apply, db, {**delta, **bad})

        # Failure after two successful DDL statements must undo both of them.
        db.execute("INSERT INTO forms(title,fields_json) VALUES ('A','[]'), ('B','[]')")
        additions = [
            {
                "operation": "addField",
                "collection": "forms",
                "field": {"type": "integer", "name": "score", "default": 0},
            },
            {
                "operation": "addIndex",
                "collection": "forms",
                "index": {"fields": ["score"], "unique": True},
            },
        ]
        target = load(V3 / "renamed.json")
        target["collections"][0]["fields"].append(additions[0]["field"])
        target["collections"][0]["indexes"] = [additions[1]["index"]]
        failing = {
            **delta,
            "toFingerprint": fingerprint_v3(target),
            "operations": delta["operations"] + additions,
        }
        if engine == "postgres":
            import psycopg

            unique_error = psycopg.errors.UniqueViolation
        else:
            unique_error = sqlite3.IntegrityError
        try:
            changeset.apply(db, failing)
        except unique_error:
            pass
        else:
            raise AssertionError("expected unique index failure")
        check(
            db.execute("SELECT title FROM forms ORDER BY title").fetchall() == [("A",), ("B",)],
            "rollback",
        )
        check(db.execute("SELECT revision FROM _entity_state").fetchone() == (0,), "revision drift")
        check(db.execute("SELECT count(*) FROM _entity_changes").fetchone() == (0,), "receipt drift")
        changeset.apply(db, delta)
        reject(changeset.apply, db, {**delta, "baseRevision": 1})
        reject(changeset.apply, db, {**delta, "idempotencyKey": "stale"})

    ops = [
        {"operation": "renameCollection", "from": "companies", "to": "firms"},
        {
            "operation": "renameForeignKey",
            "collection": "contacts",
            "from": "companyId",
            "to": "firmId",
        },
        {"operation": "renameField", "collection": "contacts", "from": "company", "to": "firm"},
        {"operation": "renameField", "collection": "products", "from": "currency", "to": "isoCode"},
        {"operation": "renameThrough", "collection": "deals", "from": "dealProducts", "to": "lines"},
        {
            "operation": "addCollection",
            "collection": {
                "name": "groups",
                "idStrategy": "integer",
                "fields": [
                    {
                        "name": "label",
                        "type": "string",
                        "maxLength": 20,
                        "required": True,
                        "nullable": True,
                    }
                ],
            },
        },
        {
            "operation": "relaxField",
            "collection": "groups",
            "field": "label",
            "required": False,
            "maxLength": 40,
        },
        {
            "operation": "addField",
            "collection": "firms",
            "field": {"name": "notes", "type": "text", "default": "a';b"},
        },
        {
            "operation": "addField",
            "collection": "firms",
            "field": {
                "name": "groups",
                "type": "manyToMany",
                "through": "firmGroups",
                "target": "groups",
            },
        },
        {"operation": "addIndex", "collection": "firms", "index": {"fields": ["notes"]}},
    ]
    target = deepcopy(SALES)
    for op in ops:
        changeset.step(target, op)
    check(target["collections"][2]["fields"][3]["currencyField"] == "isoCode", "currency reference")
    delta = {
        **delta,
        "fromFingerprint": fingerprint_v3(SALES),
        "toFingerprint": fingerprint_v3(target),
        "operations": ops,
    }
    with database(SALES, engine) as db:
        changeset.bind(db, SALES)
        db.execute("INSERT INTO companies(name) VALUES ('A')")
        db.execute("INSERT INTO contacts VALUES ('01M8Z2F326RMQZTZ6DK2JQADCG',1,'a@example.com')")
        changeset.apply(db, delta)
        db.execute("INSERT INTO groups(label) VALUES ('local')")
        db.execute("INSERT INTO firm_groups VALUES(1,1)")
        check(
            db.execute("SELECT notes FROM firms JOIN contacts ON firms.id=contacts.firm_id").fetchone()
            == ("a';b",),
            "backfill",
        )
        conflict(db, "DELETE FROM firms")
        db.execute("SELECT source_id FROM lines")
    print("OK", engine, "atomic ChangeSet, retries and rollback")


def cli_cases():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "input.json"
        for field, message in [
            ({"type": "json", "schema": {"type": "bogus"}}, "invalid schema"),
            ({"type": "text", "default": chr(0xD800)}, "surrogate"),
        ]:
            model = deepcopy(MODEL3)
            model["collections"][0]["fields"] = [{"name": "data", **field}]
            path.write_text(json.dumps(model))
            p = subprocess.run(
                [sys.executable, ROOT / "tools/entity.py", path],
                check=False,
                capture_output=True,
                text=True,
            )
            check(p.returncode == 2 and message in p.stderr and "Traceback" not in p.stderr, p.stderr)

    importer = [sys.executable, ROOT / "interop/legacy_fields.py"]
    raw = b'[{"name":"minutes","kind":"number","meta":{"kind":"x"}}]'
    translated = subprocess.run(importer, check=True, input=raw, capture_output=True).stdout
    check(
        parse(translated) == [{"name": "minutes", "type": "number", "meta": {"kind": "x"}}],
        "legacy rename",
    )
    check(
        parse(
            subprocess.run(
                [*importer, "--to-legacy-go"], check=True, input=translated, capture_output=True
            ).stdout
        )
        == parse(raw),
        "legacy reverse",
    )
    for bad in [b'[{"type":"x","kind":"x"}]', b'[{"kind":"a","kind":"b"}]', b'[{"Kind":"x"}]']:
        res = subprocess.run(importer, input=bad, check=False, capture_output=True)
        check(res.returncode == 2 and not res.stdout, "ambiguous legacy import")


def semantics(interop):
    Schema.check_schema(changeset.CHANGE.schema)
    vector = load(V3 / "fingerprint.json")
    model = vector["model"]
    check(canonical(normalized(model)).decode() == vector["canonical"], "canonical bytes")
    check(fingerprint_v3(model) == vector["fingerprint"], "wrong v3 hash")
    for edit in ({"unique": True}, {"nullable": True}, {"default": "draft"}, {"required": True}):
        changed = deepcopy(model)
        changed["collections"][0]["fields"][0].update(edit)
        check(fingerprint_v3(changed) != vector["fingerprint"], "ignored semantic change")
    other = deepcopy(model)
    other["$schema"] = MODEL.schema["$id"]
    c = other["collections"][0]
    c.update(title="Label", indexes=[], timestamps=False, singleton=False, versioned=False)
    c["fields"][0].update(title="State", nullable=False, unique=False, required=False)
    c["fields"][0]["options"][0]["label"] = "Draft"
    check(fingerprint_v3(other) == vector["fingerprint"], "UI changed v3 binding")
    ordered = deepcopy(CMS)
    posts = ordered["collections"][2]
    posts["indexes"].append({"fields": ["title"]})
    shuffled = deepcopy(ordered)
    shuffled["collections"][2]["indexes"].reverse()
    next(f for f in shuffled["collections"][2]["fields"] if "options" in f)["options"].reverse()
    check(fingerprint_v3(ordered) == fingerprint_v3(shuffled), "unordered declaration drift")
    posts["indexes"][0]["fields"].reverse()
    check(fingerprint_v3(ordered) != fingerprint_v3(shuffled), "lost compound index order")
    permutations = []
    for case in vector["permutations"]:
        doc = load(ROOT / case["model"])
        if "order" in case:
            names = [c["name"] for c in doc["collections"]]
            check(sorted(case["order"]) == sorted(names) and case["order"] != names, case)
            doc["collections"].sort(key=lambda c: case["order"].index(c["name"]))
        for name, order in case.get("fields", {}).items():
            c = next(c for c in doc["collections"] if c["name"] == name)
            check(
                sorted(order) == sorted(f["name"] for f in c["fields"])
                and order != [f["name"] for f in c["fields"]],
                case,
            )
            c["fields"].sort(key=lambda f: order.index(f["name"]))
        check(case["same"] and fingerprint_v3(doc) == case["fingerprint"], case)
        check(fingerprint_v3(doc) == fingerprint_v3(load(ROOT / case["model"])), case)
        permutations.append(doc)
    if interop:
        for doc in [
            model,
            other,
            CMS,
            SALES,
            ordered,
            shuffled,
            MODEL3,
            load(V3 / "renamed.json"),
            *permutations,
        ]:
            output = subprocess.run(
                ["node", ROOT / "interop/fingerprint.ts"],
                input=canonical(doc),
                check=True,
                capture_output=True,
            )
            check(output.stdout.decode().strip() == fingerprint_v3(doc), "TypeScript fingerprint drift")
        for bad in [dict(CMS, unknown=True), dict(CMS, collections=CMS["collections"][2:3])]:
            output = subprocess.run(
                ["node", ROOT / "interop/fingerprint.ts"],
                input=canonical(bad),
                check=False,
                capture_output=True,
            )
            check(output.returncode == 1 and not output.stdout, "unvalidated TypeScript hash")
        print("OK Python / TypeScript v3 fingerprints")
    for key in ("title", "required", "label"):
        changed = deepcopy(model)
        del changed["collections"][0]["fields"][1]["default"][key]
        check(fingerprint_v3(changed) != vector["fingerprint"], "lost JSON default key")
    changed = deepcopy(model)
    del changed["collections"][0]["fields"][1]["schema"]["properties"]["title"]
    check(fingerprint_v3(changed) != vector["fingerprint"], "lost schema key")
    for id_name in ("rowId", "oId"):
        doc = deepcopy(SALES)
        doc["collections"][1]["fields"][0]["foreignKey"] = id_name
        validate(doc)
    doc = deepcopy(SALES)
    curr = doc["collections"][2]["fields"][2]
    del curr["required"]
    reject(validate, doc)
    curr["default"] = "EUR"
    validate(doc)
    check(
        record(doc, "products", {"sku": "A", "name": "x", "priceMinor": 1}, "create")["currency"]
        == "EUR",
        "currency",
    )
    doc = deepcopy(CMS)
    posts = doc["collections"][2]
    posts["indexes"].append({"fields": ["title"]})
    sql = changeset.projection(doc, "sqlite")["indices"]
    posts["indexes"].reverse()
    doc["collections"].reverse()
    check(sql == changeset.projection(doc, "sqlite")["indices"], "unstable index name")
    posts["indexes"].append({"fields": ["title"], "unique": True})
    reject(validate, doc)


def run_contract(adapters, direct, model, name, mode, schema, raw, valid, expected=None):
    for cmd in adapters:
        run_adapter(cmd, raw, valid, schema=schema, expected=expected)
    for cmd in direct:
        run_adapter([*cmd, model, name, mode], raw, valid, expected=expected)


def generic_tests(tmp, adapters, direct):
    seen = set()
    for case in load(V3 / "collections.json"):
        source = ROOT / "examples/v3" / (case["model"] + ".json")
        model = load(source)
        name = case["collection"]
        schema = compile_record(model, name)
        Schema.check_schema(schema)
        path = Path(tmp) / (name + ".schema.json")
        path.write_bytes(canonical(schema))
        seen.update(f["type"] for c in model["collections"] if c["name"] == name for f in c["fields"])
        good = case["record"]
        record(model, name, good, "read")
        Schema(schema).validate(good)
        run_contract(adapters, direct, source, name, "read", path, canonical(good), True)
        if name == "products":
            raw = canonical(good)
            for literal in [b"-0", b"1.0", b"1e0", b"9007199254740993"]:
                malformed = raw.replace(b"-1250", literal)
                run_contract(adapters, direct, source, name, "read", path, malformed, False)
        bad = [{**good, **patch} for patch in case["invalid"]]
        bad.append({k: v for k, v in good.items() if k != "id"})
        for row in bad:
            reject(record, model, name, row, "read")
            if not any(
                type(v) is float or (type(v) is int and abs(v) > 2**53 - 1) for v in flatten(row)
            ):
                reject(Schema(schema).validate, row)
            run_contract(adapters, direct, source, name, "read", path, json.dumps(row).encode(), False)
    check(seen == set(REGISTRY["types"]), "missing field type in exchange fixtures")
    print("OK all 13 types, CMS/CRM/PIM closed read schemas,", len(adapters), "external codecs")


def write_tests(tmp, adapters, direct):
    vectors = load(V3 / "writes.json")
    models = {m: load(ROOT / "examples/v3" / (m + ".json")) for m in ("cms", "crm-pim")}
    models.update(vectors["models"])
    sources = {}
    for label, model in models.items():
        sources[label] = Path(tmp) / (label + ".entity.json")
        sources[label].write_bytes(canonical(model))
    contracts = {}
    modes = set()
    for case in vectors["cases"]:
        model, name, mode = models[case["model"]], case["collection"], case["mode"]
        modes.add(mode)
        key = (case["model"], name, mode)
        if key not in contracts:
            path = Path(tmp) / ("-".join(key) + ".write.json")
            path.write_bytes(canonical(compile_write(model, name, mode)))
            contracts[key] = path
        raw = json.dumps(case["input"]).encode()
        if case["valid"]:
            expected = record(model, name, case["input"], mode)
            check(expected == case["result"], case)
        else:
            expected = None
            reject(record, model, name, case["input"], mode)
        run_contract(
            adapters,
            direct,
            sources[case["model"]],
            name,
            mode,
            contracts[key],
            raw,
            case["valid"],
            expected,
        )
    check(modes == {"create", "patch"}, "missing write mode")
    print(
        "OK",
        len(vectors["cases"]),
        "create/patch vectors, defaults and explicit write results,",
        len(adapters),
        "external codecs",
    )


def flatten(value):
    if isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from flatten(item)
    else:
        yield value


def cabinet_fields(app, cases, snapshot, adapters, tmp):
    count = 0
    for case in cases:
        name, key = case["collection"], case["field"]
        current = snapshot[name][0]
        contract = cabinet_rules.write_contract(app, name, "patch")
        out = Path(tmp) / "cabinet.write.json"
        out.write_bytes(canonical(contract))
        for valid, values in [(True, case["accept"]), (False, case["reject"])]:
            for v in values:
                patch = {key: v}
                if valid:
                    check(cabinet_rules.write(app, name, patch, current) == patch, patch)
                else:
                    reject(cabinet_rules.write, app, name, patch, current)
                for cmd in adapters:
                    run_adapter(cmd, canonical(patch), valid, schema=out)
                count += 1
    return count


def cabinets(engines, adapters, interop, tmp, direct):
    """Reference cabinet models: validation, DDL, bind with drift check, fingerprints and read codecs."""
    from catalog import table_names, verify

    files = sorted((ROOT / "examples/v3/cabinets").glob("*.entity.json"))
    check(len(files) == 5, "expected five reference cabinet models")
    reads = fields = 0
    cases = load(ROOT / "examples/v3/cabinets/field-cases.json")
    for path in files:
        app = load(path)
        validate(app)
        check(app == cabinet_rules.project_currencies(app), "currency catalog drift " + path.name)
        collections = {c["name"]: c for c in app["collections"]}
        snapshot = {name: [sample_record(c, collections)] for name, c in collections.items()}
        cabinet_rules.check_snapshot(app, snapshot)
        test_cabinets.graph(app, snapshot, reject)
        test_portability.roundtrip(database, app, snapshot, "postgres" in engines)
        fields += cabinet_fields(app, cases.pop(app["name"]), snapshot, adapters, tmp)
        for engine in engines:
            ddl(app, engine)
            with database(app, engine) as db:
                changeset.bind(db, app)
                verify(db, app, engine)
                if engine == "sqlite":
                    names = {
                        r[0]
                        for r in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")
                    }
                else:
                    names = {
                        r[0]
                        for r in db.execute(
                            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema()"
                        )
                    }
                names -= {"sqlite_sequence", "_entity_state", "_entity_changes"}
                check(names == set(table_names(app)), f"missing tables for {path.name} on {engine}")
        if interop:
            docs = [app]
            shuffled = deepcopy(app)
            shuffled["collections"].reverse()
            for c in shuffled["collections"]:
                c["fields"].reverse()
            docs.append(shuffled)
            for doc in docs:
                output = subprocess.run(
                    ["node", ROOT / "interop/fingerprint.ts"],
                    input=canonical(doc),
                    check=True,
                    capture_output=True,
                )
                check(
                    output.stdout.decode().strip() == fingerprint_v3(doc),
                    "TypeScript fingerprint drift " + path.name,
                )
        if adapters or direct:
            for c in app["collections"]:
                schema = compile_record(app, c["name"])
                Schema.check_schema(schema)
                out = Path(tmp) / (path.stem + "." + c["name"] + ".schema.json")
                out.write_bytes(canonical(schema))
                row = snapshot[c["name"]][0]
                check(record(app, c["name"], row, "read") == row, (path.name, c["name"]))
                Schema(schema).validate(row)
                run_contract(adapters, direct, path, c["name"], "read", out, canonical(row), True)
                run_contract(
                    adapters,
                    direct,
                    path,
                    c["name"],
                    "read",
                    out,
                    canonical({**row, "unexpectedKey": 1}),
                    False,
                )
                reads += 1
    check(not cases, "untested cabinet cases")
    print("OK", fields, "cabinet field vectors,", len(adapters), "external codecs")
    print(
        "OK 5 reference cabinet models, validation, DDL, bind and drift check on",
        ", ".join(engines) + ("; Python / TypeScript fingerprints" if interop else ""),
    )
    if adapters or direct:
        print(
            "OK",
            reads,
            "cabinet collection reads,",
            len(adapters),
            "schema codecs,",
            len(direct),
            "direct model codecs",
        )
    if "postgres" in engines:
        print("OK five cabinet snapshots SQLite -> PostgreSQL -> SQLite")


def sample_record(c, collections):
    """Build one valid full-read record from field defaults, options and fixed samples."""
    ulid = "01M8Z2F326RMQZTZ6DK2JQADCG"

    def ident(target):
        return 1 if collections[target]["idStrategy"] == "integer" else ulid

    row = {"id": 1 if c["idStrategy"] == "integer" else ulid}
    if c.get("versioned"):
        row["version"] = 1
    if c.get("timestamps"):
        row.update(createdAt="2026-12-04T10:00:00Z", updatedAt="2026-12-04T10:00:00Z")
    samples = {
        "string": "sample",
        "text": "sample",
        "integer": 1,
        "money": 100,
        "boolean": True,
        "date": "2026-12-04",
        "datetime": "2026-12-04T10:00",
        "timestamp": "2026-12-04T10:00:00Z",
    }
    for f in c["fields"]:
        t = f["type"]
        key = f.get("foreignKey", f["name"])
        if t == "belongsTo" and (
            f["target"] == c["name"] or (c["name"] == "menuItems" and f.get("nullable"))
        ):
            row[key] = None
        elif f["name"] == "href" or f.get("format") == "url":
            row[key] = "https://example.org/"
        elif f.get("format") == "email":
            row[key] = "a@example.org"
        elif f.get("format") == "color":
            row[key] = "#345678"
        elif t == "manyToMany":
            row[f["name"]] = [ident(f["target"])]
        elif t == "belongsTo":
            row[key] = ident(f["target"])
        elif "default" in f:
            row[key] = f["default"]
        elif t == "enum":
            row[key] = f["options"][0]["value"]
        elif t == "decimal":
            row[key] = "1" + ("." + "0" * f["scale"] if f["scale"] else "")
        elif t == "json" and f.get("nullable"):
            row[key] = None
        elif t == "json":
            row[key] = [] if f.get("schema", {}).get("type") == "array" else {}
        else:
            v = samples[t]
            if isinstance(v, str):
                v = v + "x" * max(0, f.get("minLength", 0) - len(v))
                if "maxLength" in f:
                    v = v[: f["maxLength"]]
            row[key] = v
    return row


def build(tmp):
    target = Path(tmp)
    go = target / "exchange-go"
    subprocess.run(
        ["go", "build", "-buildvcs=false", "-mod=readonly", "-o", go, "."],
        cwd=ROOT / "interop",
        check=True,
    )
    subprocess.run(
        [
            "cargo",
            "build",
            "--locked",
            "--manifest-path",
            ROOT / "interop/rust/Cargo.toml",
            "--target-dir",
            Path(os.environ.get("CARGO_TARGET_DIR", target)),
        ],
        check=True,
    )
    return [
        [go],
        [Path(os.environ.get("CARGO_TARGET_DIR", target)) / "debug/entity-exchange"],
        ["node", ROOT / "interop/exchange.ts"],
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interop", action="store_true")
    parser.add_argument(
        "--model-adapter",
        type=Path,
        action="append",
        default=[],
        help="read a validated model directly (repeatable)",
    )
    parser.add_argument(
        "--generic-adapter",
        type=Path,
        action="append",
        default=[],
        help="full-read codec using ENTITY_RECORD_SCHEMA (repeatable)",
    )
    parser.add_argument("--postgres", action="store_true", help="also run against ENTITY_TEST_DSN")
    parser.add_argument(
        "--adapter", type=Path, action="append", default=[], help="executable record codec (repeatable)"
    )
    args = parser.parse_args()
    models()
    cli_cases()
    semantics(args.interop)
    test_cabinets.bounds(args.interop, reject)
    test_cabinets.rule_contract(reject)
    test_portability.sqlite_storage(database, conflict)
    test_portability.sqlite_references(conflict)
    test_portability.generated(database, args.postgres, reject)
    with tempfile.TemporaryDirectory() as tmp:
        adapters = build(tmp) if args.interop else []
        generic = adapters + [[path.resolve()] for path in args.generic_adapter]
        direct = [["node", ROOT / "interop/direct.mjs"]] if args.interop else []
        direct.extend([[path.resolve()] for path in args.model_adapter])
        generic_tests(tmp, generic, direct)
        write_tests(tmp, generic, direct)
        adapters.extend([[path.resolve()] for path in args.adapter])
        cabinets(
            ["sqlite", "postgres"] if args.postgres else ["sqlite"],
            generic,
            args.interop,
            tmp,
            direct,
        )
        wire_tests(adapters + [[*cmd, V3 / "model.json", "forms", "read"] for cmd in direct])
        for engine in ["sqlite", "postgres"] if args.postgres else ["sqlite"]:
            constraints(engine)
            test_cabinets.sql(database, engine, conflict, reject)
            check_changes(engine)
            test_migrations.run(database, engine, reject)
            exchange(engine, adapters)
            test_portability.longevity(database, engine)
            test_concurrency.run(engine)
