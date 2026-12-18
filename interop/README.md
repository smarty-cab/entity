# Independent conformance

Run from the repository root with Python 3.10+ and jsonschema 4.22+. The full test also
uses Go 1.27.5 (encoding/json/v2), Rust 1.100.1 with Cargo, Node 24.22.3 and PostgreSQL.
Cargo reads the checked-in lock file. A populated cache permits offline builds.

```sh
python3 -m pip install 'jsonschema>=4.22,<5' 'psycopg[binary]>=3.1,<4'
python3 tools/check.py
python3 tools/check.py --interop
ENTITY_TEST_DSN='postgresql:///entity_test' python3 tools/check.py --interop --postgres
```

Use a dedicated PostgreSQL test database with schema creation privileges. The suite creates
random schemas inside transactions and rolls them back. SQLite databases live in memory.

## External adapter protocol

Provide an executable with no arguments. Each invocation reads one raw UTF-8 JSON record
on stdin. The environment variable ENTITY_EXCHANGE_PHASE selects the closed record type.
Use [model.json](../v3/conformance/model.json) for before (the default), and
[renamed.json](../v3/conformance/renamed.json) for after. A successful read must write
the equivalent typed record to stdout and exit 0. Invalid input must exit 1. Reserve other
codes for infrastructure failures. Send diagnostics to stderr. Preserve exact key names.
An old title key is invalid after migration, including alongside caption.

```sh
python3 tools/check.py --adapter ./my-codec
python3 tools/check.py --interop --adapter ./my-codec --postgres
```

The second command needs ENTITY_TEST_DSN. Repeat --adapter to add more codecs.
One codec runs a self-check. For multiple codecs the suite exercises all ordered pairs.

## Coverage

1. Frozen v2 fingerprints, compatibility examples, valid and invalid v3 models, values,
   create/patch/read, JSON sub-schemas and independent TypeScript/Python v3 fingerprints.
2. [Parsed records](../v3/conformance/records.json), [raw strings](../v3/conformance/wire.json)
   and malformed UTF-8. The runner sends raw cases without a decode/encode pass.
3. Real DDL, relationships, unique constraints, singleton, defaults, stale writes,
   model revision checks, retries and rollback after a deliberately failing unique index.
4. Codec A → SQL via Python → ChangeSet → target model and SQL → codec B. The fixtures
   verify the new caption key and reject title. The typed codecs cover one exchange model.

The [optional starter test](starters.md) separately exercises actual storage drivers, HTTP
and administrative forms. It requires two externally built binaries and runs outside core CI.
