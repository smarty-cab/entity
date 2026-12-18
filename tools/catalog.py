"""Compare the live catalog with a fresh projection on the same SQL engine."""

import re
import sqlite3
from contextlib import closing

from entity import check, ddl, projection, snake


def table_names(app):
    return sorted(
        {snake(c["name"]) for c in app["collections"]}
        | {snake(f["through"]) for c in app["collections"] for f in c["fields"] if "through" in f}
    )


def sqlite_columns(sql):
    # SQLite has no CHECK catalog. Compare the generated column clauses as tokens,
    # accepting ALTER's changed whitespace and physical column order. Preserve literals.
    tokens = re.findall(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|[a-zA-Z0-9_]+|[^\s]""", sql)
    clauses, depth = [[]], 0
    for tok in tokens[tokens.index("(") + 1 :]:
        if tok == "," and depth == 0:
            clauses.append([])
            continue
        depth += (tok == "(") - (tok == ")")
        clauses[-1].append(tok)
    check(clauses[-1][-1:] == [")"], "schema drift: unsupported table suffix")
    clauses[-1].pop()
    return sorted(clauses)


def sqlite_snapshot(db, name):
    row = db.execute(
        "SELECT sql FROM main.sqlite_schema WHERE type='table' AND name=?", (name,)
    ).fetchone()
    check(row is not None and row[0], f"schema drift: missing table {name}")
    cols = sorted(tuple(r[1:]) for r in db.execute(f'PRAGMA main.table_xinfo("{name}")'))
    links = sorted(tuple(r[1:]) for r in db.execute(f'PRAGMA main.foreign_key_list("{name}")'))
    extras = db.execute(
        "SELECT type,name,sql FROM main.sqlite_schema WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY name",
        (name,),
    ).fetchall()
    return cols, links, sqlite_columns(row[0]), [tuple(r) for r in extras]


def pg_snapshot(db, namespace):
    queries = {
        "columns": """SELECT t.relname,a.attname, a.atttypid,a.atttypmod,a.attnotnull,
                      a.attidentity,a.attgenerated,a.attcollation,pg_get_expr(d.adbin,d.adrelid),
                      t.relrowsecurity,t.relforcerowsecurity,t.relispartition
                  FROM pg_attribute a JOIN pg_class t ON t.oid=a.attrelid
                  LEFT JOIN pg_attrdef d ON d.adrelid=t.oid AND d.adnum=a.attnum
                  WHERE a.attnum>0 AND NOT a.attisdropped""",
        "constraints": """SELECT t.relname,c.contype,pg_get_constraintdef(c.oid),c.convalidated,
                       c.condeferrable,c.condeferred
                  FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid WHERE true""",
        "indexes": """SELECT t.relname,i.indisunique,i.indisprimary,i.indisvalid,
                   CASE WHEN left(x.relname,11)='entity_idx_' THEN x.relname ELSE '' END,
                   split_part(pg_get_indexdef(x.oid),' USING ',2)
                FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid
                JOIN pg_class x ON x.oid=i.indexrelid WHERE true""",
        "triggers": """SELECT t.relname,g.tgname FROM pg_trigger g JOIN pg_class t ON t.oid=g.tgrelid
                       WHERE NOT g.tgisinternal""",
        "rules": """SELECT t.relname,r.rulename,r.ev_type,r.ev_enabled,r.is_instead,
                   pg_get_ruledef(r.oid)
                FROM pg_rewrite r JOIN pg_class t ON t.oid=r.ev_class
                WHERE r.rulename<>'_RETURN'""",
    }
    result = {}
    for kind, query in queries.items():
        rows = db.execute(query + " AND t.relnamespace=%s AND t.relname=ANY(%s)", namespace)
        for row in rows:
            result.setdefault((row[0], kind), []).append(tuple(row[1:]))
    return {k: sorted(v, key=repr) for k, v in result.items()}


def verify(db, app, engine):
    names = table_names(app)
    if engine == "sqlite":
        with closing(sqlite3.connect(":memory:")) as ref:
            ref.executescript(ddl(app, engine))
            for name in names:
                check(sqlite_snapshot(db, name) == sqlite_snapshot(ref, name), f"schema drift: {name}")
        return
    schema = db.execute("SELECT current_schema()::regnamespace::oid").fetchone()[0]
    check(schema, "missing PostgreSQL schema")
    rows = db.execute(
        """SELECT relname FROM pg_class WHERE relnamespace=%s AND relname=ANY(%s)
        AND relkind='r' AND relpersistence='p' AND pg_table_is_visible(oid)""",
        (schema, names),
    )
    check(sorted(r[0] for r in rows) == names, "schema drift: missing or shadowed table")
    # Keep concurrent ALTER/INDEX operations out until the enclosing transaction ends.
    db.execute(
        "LOCK TABLE " + ",".join(f'"{name}"' for name in names) + " IN SHARE UPDATE EXCLUSIVE MODE"
    )
    live = pg_snapshot(db, (schema, names))
    # Deparse defaults, CHECK expressions and FK actions using the server itself.
    # The scratch objects exist only inside a rolled-back savepoint.
    sql = projection(app, engine)
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL search_path TO pg_temp, pg_catalog")
        for group in ("tables", "constraints", "joins", "indices"):
            for statement in sql[group].values():
                db.execute(
                    statement.replace("CREATE TABLE ", "CREATE TEMP TABLE ", 1)
                    if group in ("tables", "joins")
                    else statement
                )
        temp = db.execute("SELECT pg_my_temp_schema()").fetchone()[0]
        expected = pg_snapshot(db, (temp, names))
    for key in live.keys() | expected.keys():
        check(live.get(key) == expected.get(key), f"schema drift: {key[0]} {key[1]}")
