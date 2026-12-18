# Starter transfer report

The optional [test](starter_exchange.py) uses unmodified binaries built from
[fastyrusty/starter 9f242ab](https://github.com/fastyrusty/starter/tree/9f242ab2778de8188e117ef03fccabba3a393e4f)
and [fastygo/laravel-starter ee52da4](https://github.com/fastygo/laravel-starter/tree/ee52da448d77246c08139751eebfc884085e1af2).
These are pre-release blog builds. Observations apply to those exact revisions.

| Database | Writer → reader | Native result | After explicit conversion in the disposable copy |
| --- | --- | --- | --- |
| SQLite | Rust → Go | Number and checkbox rendered as text | Correct controls and values |
| SQLite | Go → Rust | Number and checkbox rendered as text | Correct controls and values |
| PostgreSQL 16 | Rust → Go | Login HTTP 500, SQLSTATE 22P02. After session repair both controls rendered as text | Correct after both conversions |
| PostgreSQL 16 | Go → Rust | Number and checkbox rendered as text | Correct controls and values |

The writer seeds the blog and creates a Recipes type with title, minutes and vegan through
the real admin panel, then saves Pancakes. Its own editor must work first. The reader opens
a SQLite backup or a restored pg_dump with auto-migration disabled. The probe compares all
rows of posts, categories, tags, content_types and content_records in ID order, decoding
fields_json, data_json and tag_ids. It checks an existing public post, login, type editor
and record editor. It repeats the checks after explicit conversion. Coverage is limited to this blog fixture and the listed read paths.

## Two independent issues

- The Rust starter emits type. The Go starter emits kind. Either reader can display stored
  values while losing field semantics. The [legacy adapter](legacy_fields.py) converts just
  the discriminator of each immediate descriptor. It rejects missing or ambiguous keys and
  duplicate JSON keys. It preserves nested domain keys. Use the adapter only for these pinned
  legacy field arrays. It does not map the whole admin vocabulary into Entity field declarations.
- sessions.user_id is INTEGER in the Rust SQLite schema, bigint in Rust PostgreSQL and
  text in Go. A ULID written by Go fails on the restored bigint column. The diagnostic
  alters only the isolated PostgreSQL copy after detecting that specific failure.
  The durable fix belongs in the starter migrations. Align user ID types and issue fresh
  sessions at cutover. Framework sessions are outside Entity.

```sh
python3 interop/legacy_fields.py < legacy-go-fields.json > canonical-fields.json
python3 interop/legacy_fields.py --to-legacy-go < canonical-fields.json > old-reader-fields.json
```

Only run conversion with known source provenance. Keep the source dump. Validate actual
field definitions, relations, constraints and application behavior before a production switch.

## Reproduce

Build in the two checkouts at the revisions above. In Rust run
`cargo build --locked --features laravel-rust/database-postgres,fasty-admin/postgres`.
In Go run `go build -o site .`. From this repository run the following as an unprivileged user.

```sh
python3 -m pip install 'httpx==0.28.1' 'psycopg[binary]>=3.1,<4'
python3 interop/starter_exchange.py --rust /path/to/rust/target/debug/site --go /path/to/go/site --postgres
```

Omit --postgres for SQLite only. The PostgreSQL run needs initdb, pg_ctl, createdb, pg_dump
and pg_restore on PATH. The script uses temporary directories and a new loopback cluster.
It accepts no existing database or credentials. A native mismatch returns a failing exit
status even when both adapted transfers work. An adapter is not proof of native compatibility.
