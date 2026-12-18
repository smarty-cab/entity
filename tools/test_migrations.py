"""Regression probes against real catalogs. Run from check.py on either engine."""

from copy import deepcopy

import changeset
from entity import ROOT, check, fingerprint, load, validate

FIXTURES = ROOT / "v3/conformance"


def request(app, revision, token, *ops):
    target = deepcopy(app)
    for op in ops:
        changeset.step(target, op)
    validate(target)
    return target, {
        "version": 3,
        "baseRevision": revision,
        "idempotencyKey": token,
        "fromFingerprint": fingerprint(app),
        "toFingerprint": fingerprint(target),
        "operations": list(ops),
    }


def run(database, engine, reject):
    app = load(FIXTURES / "model.json")
    change = load(FIXTURES / "rename.json")
    with database(app, engine) as db:
        db.execute(
            "CREATE TABLE _entity_state (id INTEGER PRIMARY KEY CHECK(id=1),revision BIGINT NOT NULL,model TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE _entity_changes (token TEXT PRIMARY KEY,hash TEXT NOT NULL,revision BIGINT NOT NULL,fingerprint TEXT NOT NULL)"
        )
        mark = "?" if engine == "sqlite" else "%s"
        db.execute(
            f"INSERT INTO _entity_state VALUES (1,0,{mark})", (changeset.canonical(app).decode(),)
        )
        reject(changeset.apply, db, change)
        reject(changeset.upgrade_binding, db, app, 1)
        check(changeset.upgrade_binding(db, app, 0) == fingerprint(app), "upgrade binding")
        changeset.apply(db, change)
        db.execute("UPDATE _entity_changes SET revision=100")
        reject(changeset.apply, db, change)
    # Binding serializes sorted object keys. DDL defaults must use the same encoding.
    unordered = deepcopy(app)
    unordered["collections"][0]["fields"].append(
        {"name": "doc", "type": "json", "default": {"z": 1, "a": {"z": "x", "a": True}}}
    )
    _, copy = request(
        unordered, 0, "label", {"operation": "setMetadata", "collection": "forms", "value": "Forms"}
    )
    with database(unordered, engine) as db:
        changeset.bind(db, unordered)
        changeset.apply(db, copy)
        check(changeset.apply(db, copy)["replayed"], "JSON default identity drift")
    for sql in (
        "ALTER TABLE forms RENAME COLUMN title TO headline",
        "ALTER TABLE forms ADD COLUMN untracked TEXT",
        "CREATE UNIQUE INDEX unexpected ON forms(fields_json)",
    ):
        with database(app, engine) as db:
            db.execute(sql)
            reject(changeset.bind, db, app)
    with database(app, engine) as db:
        changeset.bind(db, app)
        db.execute("ALTER TABLE forms RENAME COLUMN title TO headline")
        _, add = request(
            app,
            0,
            "extra",
            {
                "operation": "addField",
                "collection": "forms",
                "field": {"name": "note", "type": "text", "nullable": True},
            },
        )
        reject(changeset.apply, db, add)
        check(db.execute("SELECT revision FROM _entity_state").fetchone() == (0,), "drift moved state")

    with database(app, engine) as db:
        changeset.bind(db, app)
        first = changeset.apply(db, change)
        target = load(FIXTURES / "renamed.json")
        _, second = request(
            target,
            1,
            "next",
            {
                "operation": "addField",
                "collection": "forms",
                "field": {"name": "note", "type": "text", "nullable": True},
            },
        )
        latest = changeset.apply(db, second)
        replay = changeset.apply(db, change)
        check(
            replay
            == {
                **first,
                "replayed": True,
                "currentRevision": 2,
                "currentFingerprint": latest["fingerprint"],
            },
            "stale replay",
        )
        db.execute("ALTER TABLE forms RENAME COLUMN caption TO other")
        reject(changeset.apply, db, change)

    with database(app, engine) as db:
        changeset.bind(db, app)
        if engine == "postgres":
            db.execute("SET LOCAL standard_conforming_strings=off")
        else:
            db.execute("PRAGMA ignore_check_constraints=ON")
        reject(changeset.apply, db, change)
    with database(app, engine) as db:
        changeset.bind(db, app)
        db.execute("CREATE TEMP TABLE forms(x INTEGER)")
        reject(changeset.apply, db, change)
    with database(app, engine) as db:
        changeset.bind(db, app)
        db.execute("UPDATE _entity_state SET revision=7")
        reject(changeset.apply, db, {**change, "baseRevision": 7})
    with database(app, engine) as db:
        db.rollback()
        reject(changeset.bind, db, app)
        reject(changeset.apply, db, change)

    # Same tables and column names, different effective constraint.
    cms = load(ROOT / "examples/v3/cms.json")
    with database(cms, engine) as db:
        for name, key, value in [
            ("category", "onDelete", "restrict"),
            ("featured", "default", True),
            ("slug", "unique", False),
            ("coverImage", "nullable", False),
        ]:
            mismatched = deepcopy(cms)
            field = next(f for f in mismatched["collections"][2]["fields"] if f["name"] == name)
            field[key] = value
            reject(changeset.bind, db, mismatched)
        changeset.bind(db, cms)
    with database(app, engine) as db:
        changeset.bind(db, app)
        db.execute("SAVEPOINT caller")
        changeset.apply(db, change)
        db.execute("ROLLBACK TO caller")
        check(db.execute("SELECT revision FROM _entity_state").fetchone() == (0,), "outer rollback lost")
        db.execute("SELECT title FROM forms")
        check(not changeset.apply(db, change)["replayed"], "rolled back receipt")
    with database(cms, engine) as db:
        changeset.bind(db, cms)
        target, metadata = request(
            cms,
            0,
            "copy",
            {
                "operation": "setMetadata",
                "collection": "posts",
                "field": "status",
                "option": "draft",
                "value": "Private",
            },
            {"operation": "setMetadata", "collection": "posts", "field": "title", "value": "Headline"},
        )
        check(fingerprint(target) == fingerprint(cms), "metadata changed identity")
        check(changeset.apply(db, metadata)["revision"] == 1, "metadata revision")
        reject(changeset.apply, db, {**metadata, "idempotencyKey": "again", "baseRevision": 1})
        reject(
            changeset.step,
            deepcopy(target),
            {"operation": "relaxField", "collection": "posts", "field": "title", "required": False},
        )
        index = next(iter(changeset.projection(cms, engine)["indices"]))
        db.execute(f'DROP INDEX "{index}"')
        reject(changeset.apply, db, metadata)

    with database(app, engine) as db:
        changeset.bind(db, app)

        def add(name, target):
            return {
                "operation": "addCollection",
                "collection": {
                    "name": name,
                    "idStrategy": "integer",
                    "fields": [
                        {
                            "type": "belongsTo",
                            "name": "peer",
                            "foreignKey": "peerId",
                            "target": target,
                            "onDelete": "restrict",
                            "required": True,
                        }
                    ],
                },
            }

        _, cycle = request(app, 0, "cycle", add("leftSide", "rightSide"), add("rightSide", "leftSide"))
        check(changeset.apply(db, cycle)["revision"] == 1, "cyclic tables")
        if engine == "sqlite":
            check(
                db.execute("PRAGMA foreign_key_list(left_side)").fetchone()[2] == "right_side",
                "missing FK",
            )
        else:
            check(
                db.execute(
                    "SELECT count(*) FROM pg_constraint WHERE conrelid='left_side'::regclass AND contype='f'"
                ).fetchone()
                == (1,),
                "missing FK",
            )
    if engine == "postgres":
        rule = "CREATE RULE no_cascade AS ON DELETE TO posts DO INSTEAD NOTHING"
        with database(cms, engine) as db:
            db.execute(rule)
            try:
                changeset.bind(db, cms)
            except ValueError as e:
                check("schema drift" in str(e), e)
            else:
                raise AssertionError("bind accepted a PostgreSQL rule")
        with database(cms, engine) as db:
            changeset.bind(db, cms)
            db.execute(rule)
            _, extra = request(
                cms,
                0,
                "rule",
                {
                    "operation": "addField",
                    "collection": "posts",
                    "field": {"name": "note", "type": "text", "nullable": True},
                },
            )
            try:
                changeset.apply(db, extra)
            except ValueError as e:
                check("schema drift" in str(e), e)
            else:
                raise AssertionError("apply accepted a PostgreSQL rule")
            check(db.execute("SELECT revision FROM _entity_state").fetchone() == (0,), "rule moved state")
    print("OK", engine, "drift, transaction ownership, metadata, cycles and historical replay")
