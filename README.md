# Entity

Entity is an open specification for application data. A JSON document defines collections,
fields, relationships and storage invariants. Implement it in your own language using the
specification and fixtures. No SmartyCab account, runtime or schema service is required.

| Version | Status | Resources |
| --- | --- | --- |
| v3 | Release Candidate (pre-freeze), `urn:smarty-cab:entity:3`, pending final review before tagging `v3.0.0` | [Specification](v3/README.md) · [Schema](v3/application.schema.json) · [Types](v3/field-types.json) |
| v2 | Frozen snapshot from workspace | [Compatibility and fingerprints](v2/README.md) |
| v1 | Original published contract | [Schema](v1/application.schema.json) · [Catalog](examples/catalog.json) |

[Agent guide](HARNESS.md) · [Reference vectors](v3/conformance/) · [Cross-language tests](interop/README.md) · [Starter transfer results](interop/starters.md)

## Quick start

Start with the [CMS](examples/v3/cms.json) or [CRM and PIM](examples/v3/crm-pim.json).
Five larger [reference cabinet models](examples/v3/cabinets/) cover a starter CMS, a restaurant with mini PIM,
a link-in-bio platform with invites, a modular CRM and smart home with Home Lab.
Their [application rules](rules/) live in a separate, optional draft.
The reference tools use Python 3.10+. After installing dependencies the basic suite runs offline.

```sh
python3 -m pip install 'jsonschema>=4.22,<5'
python3 tools/check.py
python3 tools/entity.py examples/v3/cms.json
python3 tools/entity.py examples/v3/cms.json --record create posts examples/v3/post.create.json
python3 tools/entity.py examples/v3/cms.json --record-schema posts
python3 tools/entity.py examples/v3/cms.json --fingerprint
python3 tools/changeset.py v3/conformance/model.json v3/conformance/rename.json --revision 0 --sql sqlite
python3 tools/entity.py examples/v3/cms.json --sql sqlite
python3 tools/entity.py examples/v3/crm-pim.json --sql postgres
```

The commands above print previews. The model tool emits DDL for an empty database,
validates create, patch and read requests and generates a closed full-read JSON Schema.
Create validation fills defaults. Database constraints enforce uniqueness and references.

[ChangeSet](v3/changeset.md) checks the binding and physical schema inside the caller's transaction.
Operations cover additive changes, explicit renames, limited relaxation and presentation metadata.
ChangeSet v3.0 is non-destructive; the adapter rejects destructive changes, which are reserved
for v3.1. Draft 2 installations need an explicit binding upgrade.
Pin the exact contract revision and verify `sha256sum -c SHA256SUMS` from the root.
File checksums and model identity serve different purposes.

**Existing starter compatibility.** Direct transfer between the tested Rust and Go builds can
change the types displayed in the editor. PostgreSQL also exposed incompatible session identifiers
when transferring from Rust to Go. See the [report and adapter](interop/starters.md).

## SmartyCab Entity v1

The original application schema is a standalone JSON Schema Draft 2020-12 document.
For editor completion use [the raw schema](https://raw.githubusercontent.com/smarty-cab/entity/main/v1/application.schema.json)
as the root $schema value. For reproducible downloads replace main with a commit SHA in the
download URL. Save a local copy for offline use.

<a id="&#1089;&#1090;&#1088;&#1091;&#1082;&#1090;&#1091;&#1088;&#1072;"></a>
### Structure

Version 1 describes a single main SQLite data source. The runtime supplies the database path.
An application has 1–32 collections of 1–64 fields. Each collection receives an integer id.

| Type | Record representation |
| --- | --- |
| string | Nonempty string up to 255 characters |
| integer | Integer from 0 to 2147483647 |
| decimal | Nonnegative decimal string with two fractional digits. Total precision 3–15 and scale 2 |
| belongsTo | Positive ID in the target collection, stored under foreignKey |

The default required flag is false. Optional values may be omitted. An example product is
`{"title":"Tea","price":"120.00","categoryId":1}`.

The v1 loader additionally checks case-insensitive name uniqueness, target existence,
foreign key collisions and the reserved names id, constructor, prototype, rowid and oid.
The database checks reference existence on write. The basic test suite validates the original catalog.

Apache-2.0. Frozen versions retain their original examples and identity rules.
