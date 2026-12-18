"""Portable, non-destructive subset of ChangeSet v3. CLI is preview-only."""

import argparse
import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy

from entity import (
    ROOT,
    Schema,
    ValidationError,
    canonical,
    check,
    digest,
    fingerprint,
    load,
    parse,
    portable,
    projection,
    snake,
    validate,
)

CHANGE = Schema(load(ROOT / "v3/changeset.schema.json"))


def find(items, name, key="name"):
    for item in items:
        if item.get(key) == name:
            return item
    raise ValueError(f"unknown {key}: {name}")


def step(app, op):
    """Edit a private model copy and return the physical rename, if any."""
    kind = op["operation"]
    if kind == "addCollection":
        app["collections"].append(deepcopy(op["collection"]))
        return
    if kind == "renameCollection":
        old, new = op["from"], op["to"]
        find(app["collections"], old)["name"] = new
        for c in app["collections"]:
            for f in c["fields"]:
                if f.get("target") == old:
                    f["target"] = new
        return f'ALTER TABLE "{snake(old)}" RENAME TO "{snake(new)}";'

    c = find(app["collections"], op["collection"])
    if kind == "addIndex":
        c.setdefault("indexes", []).append(deepcopy(op["index"]))
        return
    if kind == "addField":
        f = deepcopy(op["field"])
        check(
            f.get("nullable") or "default" in f or f.get("type") == "manyToMany",
            "adding a non-null column requires a backfill default",
        )
        check(not f.get("unique"), "add uniqueness via a separate addIndex operation")
        c["fields"].append(f)
        return
    if kind == "relaxField":
        f = find(c["fields"], op["field"])
        if "required" in op:
            check(f.get("required"), "field is already optional")
            f.pop("required")
        if "maxLength" in op:
            check("maxLength" in f and op["maxLength"] > f["maxLength"], "expected larger maxLength")
            f["maxLength"] = op["maxLength"]
        return
    old, new = op["from"], op["to"]
    key = {"renameField": "name", "renameForeignKey": "foreignKey", "renameThrough": "through"}[kind]
    f = find(c["fields"], old, key)
    f[key] = new
    if key == "through":
        return f'ALTER TABLE "{snake(old)}" RENAME TO "{snake(new)}";'
    if key == "name":
        for idx in c.get("indexes", []):
            idx["fields"] = [new if k == old else k for k in idx["fields"]]
        for other in c["fields"]:
            if other.get("currencyField") == old:
                other["currencyField"] = new
        if f["type"] in ("belongsTo", "manyToMany"):
            return
    return f'ALTER TABLE "{snake(c["name"])}" RENAME COLUMN "{snake(old)}" TO "{snake(new)}";'


def plan(app, change, revision, engine):
    portable(change)
    CHANGE.validate(change)
    check(type(revision) is int and revision == change["baseRevision"], "stale revision")
    check(fingerprint(app) == change["fromFingerprint"], "source fingerprint mismatch")
    check(change["fromFingerprint"] != change["toFingerprint"], "empty transition")
    doc = deepcopy(app)
    before = projection(doc, engine)
    statements = []
    for op in change["operations"]:
        rename = step(doc, op)
        # Validate the intermediate model before using any input in executable SQL.
        after = projection(doc, engine)
        for name in sorted(before["indices"].keys() - after["indices"].keys()):
            statements.append(f'DROP INDEX "{name}";')
        if rename:
            statements.append(rename)
        if op["operation"] == "addCollection":
            name = op["collection"]["name"]
            statements.append(after["tables"][name])
            statements.extend(sql for (owner, _), sql in after["constraints"].items() if owner == name)
        elif op["operation"] == "addField" and op["field"]["type"] != "manyToMany":
            name = op["collection"]
            key = name, op["field"]["name"]
            statements.append(f'ALTER TABLE "{snake(name)}" ADD COLUMN {after["columns"][key]};')
            if key in after["constraints"]:
                statements.append(after["constraints"][key])
        if op["operation"] in ("addField", "addCollection"):
            statements.extend(sql for k, sql in after["joins"].items() if k not in before["joins"])
        statements.extend(sql for k, sql in after["indices"].items() if k not in before["indices"])
        before = after
    check(fingerprint(doc) == change["toFingerprint"], "target fingerprint mismatch")
    return doc, statements


@contextmanager
def transaction(db):
    if isinstance(db, sqlite3.Connection):
        check(db.execute("PRAGMA foreign_keys").fetchone() == (1,), "enable foreign keys first")
        db.execute("SAVEPOINT entity_change")
        try:
            yield "sqlite", "?"
            check(not db.execute("PRAGMA foreign_key_check").fetchone(), "foreign key violation")
        except BaseException:
            db.execute("ROLLBACK TO entity_change")
            raise
        finally:
            db.execute("RELEASE entity_change")
    else:
        with db.transaction():
            yield "postgres", "%s"


def bind(db, app, revision=0):
    """Initial registration after creating a database from a trusted snapshot."""
    validate(app)
    check(type(revision) is int and 0 <= revision < 2**53, "invalid initial revision")
    with transaction(db) as (_, mark):
        db.execute(
            "CREATE TABLE _entity_state (id INTEGER PRIMARY KEY CHECK(id=1), "
            "revision BIGINT NOT NULL, model TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE _entity_changes (token TEXT PRIMARY KEY, hash TEXT NOT NULL, "
            "revision BIGINT NOT NULL, fingerprint TEXT NOT NULL)"
        )
        db.execute(
            f"INSERT INTO _entity_state VALUES(1,{mark},{mark})", (revision, canonical(app).decode())
        )


def apply(db, change):
    """Return the original (revision, fingerprint) receipt even on an exact retry."""
    portable(change)
    CHANGE.validate(change)
    token, hash_ = change["idempotencyKey"], digest(change)
    with transaction(db) as (engine, mark):
        lock = " FOR UPDATE" if engine == "postgres" else ""
        if engine == "sqlite":
            db.execute("UPDATE _entity_state SET revision=revision WHERE id=1")
        revision, raw = db.execute(
            "SELECT revision,model FROM _entity_state WHERE id=1" + lock
        ).fetchone()
        previous = db.execute(
            f"SELECT hash,revision,fingerprint FROM _entity_changes WHERE token={mark}", (token,)
        ).fetchone()
        if previous:
            check(previous[0] == hash_, "idempotency key reused with a different request")
            return previous[1:]
        doc, sql = plan(parse(raw), change, revision, engine)
        for statement in sql:
            db.execute(statement)
        receipt = revision + 1, change["toFingerprint"]
        db.execute(
            f"UPDATE _entity_state SET revision={mark}, model={mark} WHERE id=1",
            (revision + 1, canonical(doc).decode()),
        )
        db.execute(
            "INSERT INTO _entity_changes VALUES (" + ",".join([mark] * 4) + ")", (token, hash_, *receipt)
        )
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("change")
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--sql", choices=["sqlite", "postgres"])
    args = parser.parse_args()
    try:
        doc, sql = plan(load(args.model), load(args.change), args.revision, args.sql or "sqlite")
        print("\n".join(sql) if args.sql else json.dumps(doc, ensure_ascii=False, indent=2))
    except (ValueError, ValidationError, OSError) as e:
        parser.error(str(e))
