"""Portable, non-destructive subset of ChangeSet v3. CLI is preview-only."""

import argparse
import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy

from catalog import verify
from entity import (
    MAX,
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
    if kind.startswith("rename"):
        check(op["from"] != op["to"], "unchanged name")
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
    if kind == "setMetadata":
        node = find(c["fields"], op["field"]) if "field" in op else c
        key = "title"
        if "option" in op:
            node = find(node.get("options", []), op["option"], "value")
            key = "label"
        check(node.get(key) != op["value"], "unchanged metadata")
        if op["value"] is None:
            del node[key]
        else:
            node[key] = op["value"]
        return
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
            check(
                f.get("nullable") or "default" in f or f["type"] == "manyToMany",
                "cannot omit field without nullable, a default or an empty relation set",
            )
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


def batches(operations):
    """A consecutive run of new collections is a single dependency group."""
    group = []
    for op in operations:
        if op["operation"] == "addCollection":
            group.append(op)
            continue
        if group:
            yield group
            group = []
        yield [op]
    if group:
        yield group


def plan(app, change, revision, engine):
    portable(change)
    CHANGE.validate(change)
    check(type(revision) is int and revision == change["baseRevision"], "stale revision")
    check(fingerprint(app) == change["fromFingerprint"], "source fingerprint mismatch")
    if change["fromFingerprint"] == change["toFingerprint"]:
        check(all(op["operation"] == "setMetadata" for op in change["operations"]), "empty transition")
    doc = deepcopy(app)
    before = projection(doc, engine)
    statements = []
    for group in batches(change["operations"]):
        op = group[0]
        for item in group:
            rename = step(doc, item)
        # Validate the intermediate model before using any input in executable SQL.
        after = projection(doc, engine)
        for name in sorted(before["indices"].keys() - after["indices"].keys()):
            statements.append(f'DROP INDEX "{name}";')
        if rename:
            statements.append(rename)
        if op["operation"] == "addCollection":
            names = [item["collection"]["name"] for item in group]
            statements.extend(after["tables"][name] for name in names)
            statements.extend(sql for (owner, _), sql in after["constraints"].items() if owner in names)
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
    check(app != doc, "empty transition")
    check(fingerprint(doc) == change["toFingerprint"], "target fingerprint mismatch")
    return doc, statements


@contextmanager
def transaction(db):
    if isinstance(db, sqlite3.Connection):
        check(db.in_transaction, "begin an outer transaction before migration")
        check(
            not db.execute(
                "SELECT 1 FROM sqlite_temp_schema WHERE type IN ('table','view','trigger')"
            ).fetchone(),
            "temporary objects could shadow migration targets",
        )
        for setting in ("ignore_check_constraints", "legacy_alter_table", "writable_schema"):
            check(
                db.execute("PRAGMA " + setting).fetchone() == (0,), "unsafe SQLite setting: " + setting
            )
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
        from psycopg.pq import TransactionStatus

        check(
            db.info.transaction_status == TransactionStatus.INTRANS,
            "begin an outer transaction before migration",
        )
        with db.transaction():
            check(
                db.execute("SHOW standard_conforming_strings").fetchone() == ("on",),
                "require standard_conforming_strings=on",
            )
            check(
                db.execute("SHOW session_replication_role").fetchone() == ("origin",),
                "disabled FK checks",
            )
            check(
                not db.execute(
                    "SELECT 1 FROM pg_class WHERE relnamespace=pg_my_temp_schema() AND relkind IN ('r','v','p')"
                ).fetchone(),
                "temporary objects could shadow migration targets",
            )
            yield "postgres", "%s"


def bind(db, app, revision=0):
    """Initial registration after creating a database from a trusted snapshot."""
    validate(app)
    check(type(revision) is int and 0 <= revision < 2**53, "invalid initial revision")
    with transaction(db) as (engine, mark):
        verify(db, app, engine)
        rev = f"BIGINT NOT NULL CHECK(revision BETWEEN 0 AND {MAX})"
        if engine == "sqlite":
            rev += " CHECK(typeof(revision) = 'integer')"
        db.execute(
            "CREATE TABLE _entity_state (id INTEGER PRIMARY KEY CHECK(id=1), "
            f"revision {rev}, model TEXT NOT NULL, checksum TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE _entity_changes (token TEXT PRIMARY KEY, hash TEXT NOT NULL, "
            f"revision {rev}, fingerprint TEXT NOT NULL)"
        )
        db.execute(
            f"INSERT INTO _entity_state VALUES(1,{mark},{mark},{mark})",
            (revision, canonical(app).decode(), digest([revision, app])),
        )


def lock_binding(db, engine):
    if engine == "sqlite":
        tables = {r[0] for r in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")}
        check({"_entity_state", "_entity_changes"} <= tables, "missing Entity journal")
        check(
            not db.execute(
                "SELECT 1 FROM main.sqlite_schema WHERE type='trigger' AND tbl_name IN ('_entity_state','_entity_changes')"
            ).fetchone(),
            "unexpected journal trigger",
        )
        db.execute("UPDATE _entity_state SET revision=revision WHERE id=1")
        return {r[1] for r in db.execute("PRAGMA main.table_info(_entity_state)")}
    rows = db.execute("""SELECT relname FROM pg_class WHERE relnamespace=current_schema()::regnamespace
        AND relname IN ('_entity_state','_entity_changes') AND relkind='r' AND pg_table_is_visible(oid)
        AND NOT relhastriggers AND NOT relrowsecurity""").fetchall()
    check(len(rows) == 2, "missing or unsafe Entity journal")
    db.execute("SELECT id FROM _entity_state WHERE id=1 FOR UPDATE")
    return {
        r[0]
        for r in db.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid='_entity_state'::regclass AND attnum>0 AND NOT attisdropped"
        )
    }


def upgrade_binding(db, trusted, revision):
    """Explicitly adopt a verified Draft 2 snapshot. Retain the original operation receipts."""
    validate(trusted)
    check(type(revision) is int and 0 <= revision < 2**53, "invalid revision")
    with transaction(db) as (engine, mark):
        check(lock_binding(db, engine) == {"id", "revision", "model"}, "expected Draft 2 binding")
        state = db.execute("SELECT revision,model FROM _entity_state WHERE id=1").fetchone()
        check(
            state and state[0] == revision and canonical(parse(state[1])) == canonical(trusted),
            "untrusted Draft 2 snapshot",
        )
        verify(db, trusted, engine)
        db.execute("ALTER TABLE _entity_state ADD COLUMN checksum TEXT NOT NULL DEFAULT ''")
        db.execute(
            f"UPDATE _entity_state SET checksum={mark} WHERE id=1", (digest([revision, trusted]),)
        )
        return fingerprint(trusted)


def apply(db, change):
    """Return both the historical operation receipt and current binding."""
    portable(change)
    CHANGE.validate(change)
    token, hash_ = change["idempotencyKey"], digest(change)
    with transaction(db) as (engine, mark):
        check(
            lock_binding(db, engine) == {"id", "revision", "model", "checksum"},
            "unexpected binding layout, use upgrade_binding for Draft 2",
        )
        state = db.execute("SELECT revision,model,checksum FROM _entity_state WHERE id=1").fetchone()
        check(state, "missing Entity state")
        revision, raw, checksum = state
        app = parse(raw)
        check(digest([revision, app]) == checksum, "binding checksum mismatch")
        current = fingerprint(app)
        verify(db, app, engine)
        previous = db.execute(
            f"SELECT hash,revision,fingerprint FROM _entity_changes WHERE token={mark}", (token,)
        ).fetchone()
        if previous:
            check(previous[0] == hash_, "idempotency key reused with a different request")
            check(
                type(previous[1]) is int
                and previous[1] == change["baseRevision"] + 1
                and previous[1] <= revision
                and previous[2] == change["toFingerprint"],
                "invalid replay receipt",
            )
            return {
                "replayed": True,
                "revision": previous[1],
                "fingerprint": previous[2],
                "currentRevision": revision,
                "currentFingerprint": current,
            }
        doc, sql = plan(app, change, revision, engine)
        for statement in sql:
            db.execute(statement)
        verify(db, doc, engine)
        receipt = revision + 1, change["toFingerprint"]
        db.execute(
            f"UPDATE _entity_state SET revision={mark}, model={mark}, checksum={mark} WHERE id=1",
            (revision + 1, canonical(doc).decode(), digest([revision + 1, doc])),
        )
        db.execute(
            "INSERT INTO _entity_changes VALUES (" + ",".join([mark] * 4) + ")",
            (token, hash_, *receipt),
        )
        return {
            "replayed": False,
            "revision": receipt[0],
            "fingerprint": receipt[1],
            "currentRevision": receipt[0],
            "currentFingerprint": receipt[1],
        }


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
