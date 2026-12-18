"""Opt-in black-box test using two separately built blog binaries and disposable databases."""

import argparse
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from legacy_fields import distinct, translate


def port():
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def check(cond, msg):
    if not cond:
        raise RuntimeError(msg)


@contextmanager
def site(binary, data, seed, url=None):
    n = port()
    data.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "AUTO_MIGRATE": str(seed).lower(),
        "APP_ENV": "local",
        "ADMIN_PASSWORD": "password",
        "APP_URL": f"http://127.0.0.1:{n}",
    }
    if url:
        env.update(DB_CONNECTION="postgres", DATABASE_URL=url)
    with (
        (data / "log").open("w") as log,
        httpx.Client(base_url=env["APP_URL"], trust_env=False, timeout=15) as client,
    ):
        proc = subprocess.Popen(
            [
                binary,
                "--host",
                "127.0.0.1",
                "--port",
                str(n),
                "--preset",
                "blog",
                "--data-dir",
                str(data),
            ],
            env=env,
            cwd=data,
            stdout=log,
            stderr=log,
        )
        try:
            for i in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("starter exited")
                try:
                    if client.get("/healthz").is_success:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.15)
            else:
                raise RuntimeError("startup timeout")
            yield client
        finally:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def submit(c, form, path, **payload):
    r = c.get(form)
    r.raise_for_status()
    token = re.search('name="_token" value="([^"]+)"', r.text)[1]
    resp = c.post(path, headers={"Referer": str(r.url), "X-CSRF-TOKEN": token}, **payload)
    check(resp.is_redirect, (path, resp.status_code, resp.text[:150]))
    return resp.headers["location"]


def login(c):
    submit(
        c, "/admin/login", "/admin/login", data={"email": "admin@example.com", "password": "password"}
    )
    c.get("/admin/").raise_for_status()


def create(c):
    login(c)
    fields = [
        {"name": k, "type": v, "label": k.title()}
        for k, v in [("title", "text"), ("minutes", "number"), ("vegan", "boolean")]
    ]
    dest = submit(
        c,
        "/admin/types/create",
        "/admin/types",
        json={
            "name": "Recipes",
            "slug": "recipes",
            "fields": fields,
            "icon": "database",
            "description": "Food",
        },
    )
    check("/edit" in dest, dest)
    dest = submit(
        c,
        "/admin/r/recipes/create",
        "/admin/r/recipes",
        data={"title": "Pancakes", "minutes": "20", "vegan": "1"},
    )
    check("/edit" in dest, dest)
    return dest


def read(c, edit, authenticate=True):
    if authenticate:
        login(c)
    c.get("/posts/one-binary").raise_for_status()
    types = c.get("/admin/types").raise_for_status()
    m = re.search(r"/admin/types/([A-Z0-9]{26})/edit", types.text)
    check(m, "missing type")
    body = c.get(m[0]).raise_for_status().text
    selected = re.findall("<option[^>]*selected[^>]*>", body)
    body = c.get(edit).raise_for_status().text
    controls = re.findall("<input[^>]*>", body)
    minutes = next(tag for tag in controls if 'name="minutes"' in tag)
    vegan = next(tag for tag in controls if 'name="vegan"' in tag and 'type="hidden"' not in tag)
    check('value="20"' in minutes, "minutes lost")
    print(
        "minutes:",
        "number" if 'type="number"' in minutes else "text",
        "vegan:",
        "checkbox" if 'type="checkbox"' in vegan else "text",
        flush=True,
    )
    return (
        'type="number"' in minutes
        and 'type="checkbox"' in vegan
        and any('value="number"' in tag for tag in selected)
        and any('value="boolean"' in tag for tag in selected)
    )


@contextmanager
def postgres(root):
    # Only a new loopback cluster. Never touch a developer's DATABASE_URL.
    path = root / "pg"
    password = secrets.token_hex(24)
    pw = root / "pw"
    pw.write_text(password + "\n")
    n = port()
    subprocess.run(
        [
            "initdb",
            "-D",
            path,
            "-U",
            "entity",
            "--locale=C",
            "-E",
            "UTF8",
            "--auth-host=scram-sha-256",
            "--auth-local=trust",
            "--pwfile",
            pw,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    ctl = ["pg_ctl", "-D", path, "-w"]
    subprocess.run(
        [*ctl, "-l", root / "pg.log", "-o", f"-h 127.0.0.1 -p {n} -k ''", "start"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    try:
        yield (
            f"postgres://entity:{password}@127.0.0.1:{n}/",
            {
                "PATH": os.environ["PATH"],
                "PGHOST": "127.0.0.1",
                "PGPORT": str(n),
                "PGUSER": "entity",
                "PGPASSWORD": password,
            },
        )
    finally:
        subprocess.run([*ctl, "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL)


@contextmanager
def connect(data, url):
    if url:
        import psycopg

        with psycopg.connect(url) as db:
            yield db
    else:
        db = sqlite3.connect(data / "database.sqlite")
        try:
            with db:
                yield db
        finally:
            db.close()


def snapshot(db):
    # Restrict the logical comparison to application tables of this blog exercise.
    result = {}
    for table in ["posts", "categories", "tags", "content_types", "content_records"]:
        cur = db.execute(f'SELECT * FROM "{table}" ORDER BY id')
        names = [desc[0] for desc in cur.description]
        records = []
        for row in cur.fetchall():
            record = dict(zip(names, row, strict=True))
            for k in ["fields_json", "data_json", "tag_ids"]:
                if k in record:
                    record[k] = json.loads(record[k], object_pairs_hook=distinct)
            records.append(record)
        result[table] = records
    return result


def same(a, b):
    # Python equality alone treats true, 1 and 1.0 as equal.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(
        b, sort_keys=True, allow_nan=False
    )


def session_type(db):
    if isinstance(db, sqlite3.Connection):
        return next(r[2] for r in db.execute("PRAGMA table_info(sessions)") if r[1] == "user_id")
    return db.execute(
        "SELECT data_type FROM information_schema.columns WHERE table_name='sessions' AND column_name='user_id'"
    ).fetchone()[0]


def exercise(writer, reader, binaries, cluster):
    source = target = None
    with TemporaryDirectory() as tmp:
        data = Path(tmp)
        if cluster:
            base, env = cluster
            for dbname in [writer, reader + "_copy"]:
                subprocess.run(["createdb", dbname], env=env, check=True)
            source = base + writer + "?sslmode=disable"
            target = base + reader + "_copy?sslmode=disable"
        origin = data / "source"
        print("postgres" if cluster else "sqlite", writer, "->", reader, flush=True)
        with site(binaries[writer], origin, True, source) as c:
            edit = httpx.URL(create(c)).path
            check(read(c, edit, authenticate=False), "writer failed its native control")
        with connect(origin, source) as db:
            before = snapshot(db)
            session = session_type(db)
        if cluster:
            archive = data / "db.dump"
            subprocess.run(["pg_dump", "-Fc", "-f", archive, writer], env=env, check=True)
            subprocess.run(["pg_restore", "-e", "-d", reader + "_copy", archive], env=env, check=True)
        else:
            with connect(origin, None) as src, connect(data, None) as dst:
                src.backup(dst)
        with connect(data, target) as db:
            check(same(snapshot(db), before), "transport changed logical records")
        converted_session = False
        try:
            with site(binaries[reader], data, False, target) as c:
                native = read(c, edit)
        except RuntimeError:
            log = (data / "log").read_text()
            if not (
                cluster
                and writer == "rust"
                and session == "bigint"
                and "22P02" in log
                and "bigint" in log
                and "sessions" in log
            ):
                raise
            converted_session = True
            with connect(data, target) as db:
                db.execute("ALTER TABLE sessions ALTER COLUMN user_id TYPE TEXT USING user_id::text")
            with site(binaries[reader], data, False, target) as c:
                native = read(c, edit)
            print("required session conversion", flush=True)
        with connect(data, target) as db:
            check(same(snapshot(db), before), "reader mutated application records")
            if not native:
                key, other = ("type", "kind") if writer == "rust" else ("kind", "type")
                fields = next(
                    row["fields_json"] for row in before["content_types"] if row["slug"] == "recipes"
                )
                translated = translate(fields, key, other)
                check(translate(translated, other, key) == fields, "irreversible translation")
                mark = "%s" if cluster else "?"
                db.execute(
                    f"UPDATE content_types SET fields_json={mark} WHERE slug='recipes'",
                    (json.dumps(translated),),
                )
        if not native:
            with site(binaries[reader], data, False, target) as c:
                check(read(c, edit), "legacy translation failed")
            with connect(data, target) as db:
                after = snapshot(db)
                recipes = next(row for row in after["content_types"] if row["slug"] == "recipes")
                recipes["fields_json"] = translate(recipes["fields_json"], other, key)
                check(same(before, after), "logical records changed")
        print(
            "postgres" if cluster else "sqlite",
            writer,
            "->",
            reader,
            "sessions.user_id",
            session,
            "native OK" if native else "native TYPE DRIFT, explicit translation OK",
            flush=True,
        )
        return native and not converted_session


def matrix(binaries, cluster=None):
    return [exercise(w, r, binaries, cluster) for w, r in [("rust", "go"), ("go", "rust")]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--go", type=Path, required=True)
    parser.add_argument("--postgres", action="store_true")
    args = parser.parse_args()
    binaries = {"rust": args.rust.resolve(), "go": args.go.resolve()}
    results = matrix(binaries)
    if args.postgres:
        with TemporaryDirectory() as tmp, postgres(Path(tmp)) as cluster:
            results.extend(matrix(binaries, cluster))
    if not all(results):
        raise SystemExit(
            "Native reader mismatch. A successful legacy translation does not establish native parity."
        )
