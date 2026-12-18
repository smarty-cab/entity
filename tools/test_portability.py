"""Reproducible model generation, physical round trips and migration endurance."""

import random
import sqlite3
import tempfile
from contextlib import closing
from copy import deepcopy

import changeset
from entity import (
    MAX,
    ROOT,
    Schema,
    canonical,
    check,
    column,
    ddl,
    fingerprint,
    load,
    parse,
    record,
    snake,
    value,
)
from record_schema import compile_record
from test_migrations import request


def sqlite_storage(database, conflict):
    app = {
        "version": 3,
        "name": "storage",
        "collections": [
            {
                "name": "samples",
                "idStrategy": "integer",
                "versioned": True,
                "fields": [
                    {"name": "qty", "type": "integer", "nullable": True},
                    {"name": "cost", "type": "money", "currency": "EUR", "nullable": True},
                ],
            }
        ],
    }
    with database(app, "sqlite") as db:
        changeset.bind(db, app)
        db.execute("INSERT INTO samples DEFAULT VALUES")
        for key in ("qty", "cost", "version"):
            conflict(db, f"UPDATE samples SET {key}=1.5")
            conflict(db, f"UPDATE samples SET {key}='NaN'")
            db.execute(f"UPDATE samples SET {key}={MAX}")
            check(db.execute(f"SELECT typeof({key}) FROM samples").fetchone() == ("integer",), key)
        conflict(db, "UPDATE _entity_state SET revision=1.5")
        conflict(db, "INSERT INTO _entity_changes VALUES('a','b',1.5,'c')")
        check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "bad SQLite integrity")
    print("OK SQLite storage classes for unbounded integers, money, versions and revisions")


def sqlite_references(conflict):
    sales = load(ROOT / "examples/v3/crm-pim.json")
    companies = next(c for c in sales["collections"] if c["name"] == "companies")
    companies["fields"].append(
        {"name": "partners", "type": "manyToMany", "target": "companies", "through": "partnerships"}
    )
    restaurant = load(ROOT / "examples/v3/cabinets/restaurant-pim.entity.json")
    with tempfile.TemporaryDirectory() as tmp:
        path = tmp + "/references.sqlite"
        with closing(sqlite3.connect(path)) as owner:
            owner.executescript(ddl(sales, "sqlite") + ddl(restaurant, "sqlite"))
            owner.executescript("""
                INSERT INTO companies(name) VALUES ('A'), ('B');
                INSERT INTO contacts VALUES ('01M8Z2F326RMQZTZ6DK2JQADCG', 1, 'a@example.org');
                INSERT INTO partnerships VALUES (1, 2);
                INSERT INTO tables(label) VALUES ('A');
                INSERT INTO reservations(id, table_id, guest_name, starts_at, created_at, updated_at)
                VALUES ('01M8Z2F326RMQZTZ6DK2JQADCH', 1, 'A', '2026-12-04T10:00',
                        '2026-12-04T09:00:00Z', '2026-12-04T09:00:00Z');
                INSERT INTO orders(id, table_id, currency, created_at, updated_at)
                VALUES ('01M8Z2F326RMQZTZ6DK2JQADCJ', 1, 'EUR',
                        '2026-12-04T09:00:00Z', '2026-12-04T09:00:00Z');
            """)
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            check(db.execute("PRAGMA foreign_keys").fetchone() == (0,), "expected FK checks off")
            for table, key in [
                ("contacts", "company_id"),
                ("reservations", "table_id"),
                ("orders", "table_id"),
                ("partnerships", "source_id"),
                ("partnerships", "target_id"),
            ]:
                for invalid in ("1.5", "'abc'", "x'01'", "0", "-1", str(MAX + 1)):
                    conflict(db, f"UPDATE {table} SET {key}={invalid}")
            conflict(db, "UPDATE contacts SET company_id=NULL")
            db.execute(f"UPDATE contacts SET company_id={MAX}")
            db.execute("UPDATE contacts SET company_id=1")
            db.execute("PRAGMA foreign_keys=ON")
            conflict(db, "UPDATE contacts SET company_id=3")
            db.execute("DELETE FROM tables")
            for table in ("reservations", "orders"):
                check(
                    db.execute(f"SELECT table_id FROM {table}").fetchone() == (None,), "setNull failed"
                )
            check(not db.execute("PRAGMA foreign_key_check").fetchall(), "dangling references")
    print("OK SQLite integer references with FK enforcement off and on")


def transfer(db, engine, app, source):
    """Import full records in dependency order and reconstruct them from physical storage."""
    mark = "?" if engine == "sqlite" else "%s"

    def insert(table, values):
        keys = ",".join(f'"{key}"' for key in values)
        params = ",".join([mark] * len(values))
        db.execute(f'INSERT INTO "{table}" ({keys}) VALUES ({params})', tuple(values.values()))

    pending = []
    joins = []
    for c in app["collections"]:
        for row in source[c["name"]]:
            record(app, c["name"], row, "read")
            params = {snake(k): row[k] for k in ("id", "version", "createdAt", "updatedAt") if k in row}
            dependencies = set()
            for f in c["fields"]:
                v = row[f.get("foreignKey", f["name"])]
                if f["type"] == "manyToMany":
                    joins.extend(
                        (snake(f["through"]), {"source_id": row["id"], "target_id": i}) for i in v
                    )
                elif f["type"] == "belongsTo":
                    params[column(f)] = v
                    if v is not None:
                        dependencies.add((f["target"], v))
                else:
                    params[column(f)] = value(f, v)
            pending.append((c["name"], params, dependencies))
    done = set()
    while pending:
        for item in list(pending):
            name, params, deps = item
            if deps <= done:
                insert(snake(name), params)
                done.add((name, params["id"]))
                pending.remove(item)
                break
        else:
            raise AssertionError("unresolved fixture references")
    for table, params in joins:
        insert(table, params)
    result = {}
    for c in app["collections"]:
        name = c["name"]
        table = snake(name)
        if engine == "postgres" and c["idStrategy"] == "integer" and source[name]:
            db.execute(
                f"""SELECT setval(pg_get_serial_sequence('{table}','id'),max(id)) FROM "{table}" """
            )
        rows = result[name] = []
        cur = db.execute(f'SELECT * FROM "{table}" ORDER BY id')
        for raw in cur.fetchall():
            data = dict(zip((x[0] for x in cur.description), raw, strict=True))
            row = {
                k: data[snake(k)]
                for k in ("id", "version", "createdAt", "updatedAt")
                if snake(k) in data
            }
            for f in c["fields"]:
                key = f.get("foreignKey", f["name"])
                if f["type"] == "manyToMany":
                    join = snake(f["through"])
                    row[key] = [
                        x[0]
                        for x in db.execute(
                            f'SELECT target_id FROM "{join}" WHERE source_id={mark} ORDER BY target_id',
                            (row["id"],),
                        )
                    ]
                    continue
                v = data[column(f)]
                if v is not None and f["type"] == "json":
                    v = parse(v)
                elif v is not None and f["type"] == "boolean":
                    check(v in (0, 1), "bad stored boolean")
                    v = bool(v)
                row[key] = v
            rows.append(record(app, name, row, "read"))
    check(canonical(result) == canonical(source), f"{engine} changed {app['name']} rows")
    return result


def roundtrip(database, app, source, postgres):
    actual = source
    for engine in ["sqlite", "postgres", "sqlite"] if postgres else ["sqlite"]:
        with database(app, engine) as db:
            actual = transfer(db, engine, app, actual)
    check(canonical(actual) == canonical(source), "round trip mismatch")


def generated(database, postgres, reject, seed=81503):
    rng = random.Random(seed)
    for i in range(20):
        scale = rng.randint(0, 8)
        high = rng.randint(1, MAX)
        fields = [
            {"name": "stock", "type": "integer", "minimum": -high, "maximum": high},
            {
                "name": "unitCost",
                "type": "money",
                "currency": rng.choice(["EUR", "JPY"]),
                "nullable": True,
            },
            {"name": "ratio", "type": "decimal", "scale": scale, "precision": 38},
            {"name": "note", "type": "string", "nullable": True},
            {"name": "tags", "type": "json", "default": []},
            {"name": "enabled", "type": "boolean", "default": False},
        ]
        if rng.choice([True, False]):
            fields.append(
                {
                    "name": "kind",
                    "type": "enum",
                    "options": [{"value": "a"}, {"value": "b"}],
                    "default": "a",
                }
            )
        rng.shuffle(fields)
        c = {
            "name": "items",
            "idStrategy": rng.choice(["integer", "ulid"]),
            "fields": fields,
            "versioned": rng.choice([False, True]),
        }
        app = {"version": 3, "name": "generated" + str(i), "collections": [c]}
        reordered = deepcopy(app)
        rng.shuffle(reordered["collections"][0]["fields"])
        check(fingerprint(app) == fingerprint(reordered), f"order drift seed {seed} case {i}")
        schema = Schema(compile_record(app, "items"))
        rows = []
        for j in range(1, 7):
            ratio = str(rng.randint(1, 10 ** (38 - scale) - 1))
            if scale:
                ratio += "." + str(rng.randrange(10**scale)).zfill(scale)
            values = {
                "stock": rng.choice([-high, 0, high]),
                "unitCost": rng.choice([-MAX, MAX, None]),
                "ratio": rng.choice(["", "-"]) + ratio,
                "tags": [j, None, {"x": "🌱", "z": False}],
                "note": rng.choice([None, "", "é", "e\u0301", "a'b\n"]),
                "enabled": rng.choice([False, True]),
            }
            pk = j * 3 if c["idStrategy"] == "integer" else str(j).zfill(26)
            row = {"id": pk, **record(app, "items", values, "create")}
            if c["versioned"]:
                row["version"] = j
            schema.validate(row)
            for invalid in ({"stock": high + 1}, {"ratio": row["ratio"] + "e0"}, {"enabled": 1}):
                reject(record, app, "items", {**row, **invalid}, "read")
                reject(schema.validate, {**row, **invalid})
            rows.append(row)
        roundtrip(database, app, {"items": rows}, postgres)
    print("OK generated models and records", seed, "20 models, 120 rows, 360 mutations")


def longevity(database, engine, steps=200):
    app = load(ROOT / "v3/conformance/model.json")
    with database(app, engine) as db:
        changeset.bind(db, app)
        db.execute(
            """INSERT INTO forms(title,fields_json) VALUES ('kept','[{"name":"a","type":"text"}]')"""
        )
        key = "title"
        first = None
        rng = random.Random(24601)
        for i in range(steps):
            new = key
            if i == 1:
                op = {
                    "operation": "addField",
                    "collection": "forms",
                    "field": {"name": "rank", "type": "integer", "default": 3},
                }
            elif i == 2:
                op = {
                    "operation": "addIndex",
                    "collection": "forms",
                    "index": {"fields": [key, "rank"]},
                }
            elif i and rng.randrange(4) == 0:
                op = {
                    "operation": "setMetadata",
                    "collection": "forms",
                    "field": key,
                    "value": "Label " + str(i),
                }
            else:
                new = "field" + str(rng.randrange(100000)) + "x" + str(i)
                op = {"operation": "renameField", "collection": "forms", "from": key, "to": new}
            target, delta = request(app, i, "step-" + str(i), op)
            receipt = changeset.apply(db, delta)
            check(receipt["revision"] == i + 1 and not receipt["replayed"], "revision drift")
            first = first or delta
            app, key = target, new
            if i % 25 == 0:
                check(changeset.apply(db, delta)["replayed"], "duplicate migration")
        check(
            db.execute(f'SELECT "{key}",version,rank,fields_json FROM forms').fetchone()
            == ("kept", 1, 3, '[{"name":"a","type":"text"}]'),
            "migration data loss",
        )
        replay = changeset.apply(db, first)
        check(
            replay["revision"] == 1
            and replay["currentRevision"] == steps
            and replay["currentFingerprint"] == fingerprint(app),
            "stale receipt",
        )
        check(
            db.execute("SELECT count(*) FROM _entity_changes").fetchone() == (steps,), "journal drift"
        )
    print("OK", engine, steps, "consecutive changes with data and replay checks")
