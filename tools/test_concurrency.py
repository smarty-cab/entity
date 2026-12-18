"""Race separate connections against disposable, committed database state."""

import os
import sqlite3
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier

import cabinet_rules
from entity import check, ddl

APP = {
    "version": 3,
    "name": "race",
    "collections": [
        {
            "name": "counters",
            "idStrategy": "integer",
            "versioned": True,
            "fields": [
                {"name": "used", "type": "integer", "minimum": 0, "default": 0},
                {"name": "capacity", "type": "integer", "minimum": 1, "default": 1},
            ],
        },
        {
            "name": "nodes",
            "idStrategy": "integer",
            "fields": [
                {
                    "name": "parent",
                    "type": "belongsTo",
                    "foreignKey": "parentId",
                    "target": "nodes",
                    "nullable": True,
                    "onDelete": "restrict",
                }
            ],
        },
    ],
}
RULES = {
    "formats": {},
    "models": {
        "race": {
            "nodes": [{"op": "acyclic", "key": "parentId"}],
            "counters": [{"op": "lte", "left": "used", "right": "capacity"}],
        }
    },
}


@contextmanager
def connections(engine):
    with tempfile.TemporaryDirectory() as temp:
        schema = "entity_race_" + uuid.uuid4().hex
        if engine == "sqlite":

            def connect():
                db = sqlite3.connect(Path(temp) / "race.db", isolation_level=None, timeout=10)
                db.execute("PRAGMA foreign_keys=ON")
                return db
        else:
            import psycopg

            def connect():
                db = psycopg.connect(os.environ["ENTITY_TEST_DSN"], autocommit=True)
                db.execute("SET statement_timeout='10s'")
                db.execute("SET search_path TO " + schema)
                return db

        with closing(connect()) as owner:
            if engine == "postgres":
                owner.execute("CREATE SCHEMA " + schema)
            try:
                if engine == "postgres":
                    owner.execute(ddl(APP, engine))
                else:
                    owner.executescript(ddl(APP, engine))
                owner.execute("INSERT INTO counters DEFAULT VALUES")
                owner.execute("INSERT INTO nodes(parent_id) VALUES (NULL),(NULL)")
                yield connect, owner
            finally:
                if engine == "postgres":
                    owner.execute("DROP SCHEMA " + schema + " CASCADE")


def run(engine):
    with connections(engine) as (connect, owner):

        def race(operation):
            start = Barrier(2, timeout=15)

            def worker(i):
                with closing(connect()) as db:
                    start.wait()
                    db.execute("BEGIN IMMEDIATE" if engine == "sqlite" else "BEGIN")
                    try:
                        won = operation(db, i)
                        db.execute("COMMIT" if won else "ROLLBACK")
                        return won
                    except BaseException:
                        db.execute("ROLLBACK")
                        raise

            with ThreadPoolExecutor(max_workers=2) as pool:
                check(sorted(pool.map(worker, (1, 2))) == [False, True], "expected exactly one winner")

        race(
            lambda db, _: (
                db.execute("UPDATE counters SET version=version+1 WHERE id=1 AND version=1").rowcount
                == 1
            )
        )
        race(
            lambda db, _: (
                db.execute(
                    "UPDATE counters SET used=used+1,version=version+1 WHERE id=1 AND used<capacity"
                ).rowcount
                == 1
            )
        )
        check(
            owner.execute("SELECT used,version FROM counters").fetchone() == (1, 3),
            "lost counter update",
        )

        def reparent(db, i):
            # Serialize the graph read and mutation with the same lock order for both writers.
            if engine == "postgres":
                db.execute("SELECT id FROM nodes ORDER BY id FOR UPDATE").fetchall()
            db.execute(f"UPDATE nodes SET parent_id={3 - i} WHERE id={i}")
            rows = [
                {"id": pk, "parentId": parent}
                for pk, parent in db.execute("SELECT id,parent_id FROM nodes")
            ]
            try:
                cabinet_rules.check_snapshot(APP, {"nodes": rows}, RULES)
            except ValueError as error:
                if str(error) != "cycle via parentId":
                    raise
                return False
            return True

        race(reparent)
        check(
            owner.execute("SELECT count(parent_id) FROM nodes").fetchone() == (1,), "concurrent cycle"
        )
    print("OK", engine, "competing version writes, last invitation and opposing parent changes")
