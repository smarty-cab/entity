# Model identity and ChangeSet v3

## Canonical bytes

Validate the model first. Make a copy and remove only the following properties.

| Location | Remove |
| --- | --- |
| root | the optional verified $schema |
| collection | title, false timestamps/versioned/singleton, empty indexes |
| field | title, false required/nullable/unique, minLength equal to zero |
| enum option | label |
| index | false unique |

Sort collections by name and the fields of each collection by name, in Unicode scalar order.
Sort index declarations lexicographically by the sequence of logical field names.
Preserve the order of the fields within each index. Sort enum options by value in Unicode
scalar order. The presentation layer owns display ordering, so declaration order of collections,
fields, indexes and options does not change the fingerprint. Keep all other arrays in order. Preserve every member of schema and default, including names like required,
title and label. Sort **all** object keys recursively in Unicode scalar order (equivalently,
lexicographic UTF-8 bytes). No Unicode normalization. Use compact JSON without spaces or a
trailing newline. Encode strings as JSON.stringify does, with only quote, backslash and control
characters escaped. Use the short escapes for backspace, tab, line feed, form feed and carriage
return, otherwise lowercase four-digit Unicode escapes for U+0000–001F. Write integers in
base 10 without leading zeros, zero as 0. Encode as UTF-8 without a BOM.

The fingerprint is `3:` and the lowercase hex SHA-256 of those bytes.
[The vector](conformance/fingerprint.json) deliberately tests ordering where default JavaScript
UTF-16 ordering differs. [Python](../tools/entity.py) and [TypeScript](../interop/fingerprint.ts)
implement the algorithm independently. The TypeScript CLI validates UTF-8 JSON, model shape and semantic constraints before hashing. This is a model identity. Pin the release separately using SHA256SUMS.
Keep the [v2 rules](../v2/README.md) for v2 documents.

## Transition

A [ChangeSet](changeset.schema.json) is a separate document. The example changes
[forms.title](conformance/model.json) to [forms.caption](conformance/renamed.json)
using an [explicit transition](conformance/rename.json). Preview the target or the DDL locally.

```sh
python3 tools/entity.py v3/conformance/model.json --fingerprint
python3 tools/changeset.py v3/conformance/model.json v3/conformance/rename.json --revision 0
python3 tools/changeset.py v3/conformance/model.json v3/conformance/rename.json --revision 0 --sql postgres
```

Use the trusted stored snapshot. Compare baseRevision and fromFingerprint. Apply operations
sequentially on a copy. Validate consecutive addCollection operations as a group, creating
all tables in the group before adding PostgreSQL foreign keys. Other operations validate individually.
This allows mutual targets.
Mutually referencing new collections, such as two addCollection operations whose belongsTo
fields point at each other, must therefore appear as consecutive addCollection operations in
the ChangeSet. Targets are resolved after the whole consecutive block is added. A cycle split
by any other operation fails with an unknown target. The ChangeSet v3 identifier is
`urn:smarty-cab:changeset:3`. Inserting the first rows into a mandatory cycle still needs a separate
loading strategy because the reference foreign keys are immediate. Require a changed model and an exact
toFingerprint match before executing SQL. Stage dependent objects in valid order.
The destination field, table or index definition must satisfy the full application schema.

| Operation | Parameters and effect |
| --- | --- |
| renameCollection | from, to. Rewrite incoming targets, including self-references. |
| renameField | collection, from, to. Rewrite logical indexes and currencyField. For relations the foreignKey or through name is independent. |
| renameForeignKey | collection, from, to. Rename the physical column and its wire key. |
| renameThrough | collection, from, to. Rename the join table. |
| addCollection | collection object. Add its table, relationships and indexes. |
| addField | collection name and field object. Require nullable, a valid default or manyToMany. A manyToMany creates a through table. Add uniqueness in a separate addIndex step. |
| addIndex | collection name and index object. A unique index can fail against existing rows. |
| relaxField | collection and field names with required=false and/or a larger maxLength. Removing required must actually permit omission via nullable, a default or an empty manyToMany set. |
| setMetadata | collection, optional field, optional enum option value, and value. Set the collection or field title, or an option label. Pass null to remove. Only metadata-only requests may retain the same fingerprint, and they must change the document. |

The preview prints SQL statements without transaction or journal handling. The reference
[Python adapter](../tools/changeset.py) accepts sqlite3 and psycopg 3 connections in a dedicated
database or schema. Use an explicit outer transaction for bind, upgrade_binding and apply.
On SQLite enable foreign_keys before BEGIN. Keep ignore_check_constraints, legacy_alter_table
and writable_schema off. On PostgreSQL use a trusted schema, standard_conforming_strings=on,
session_replication_role=origin and a role with TEMP and schema migration privileges. Use
a dedicated connection without temporary tables or views. Savepoints isolate failed attempts.
Commit the outer transaction to persist results. Rolling it back discards successful changes too.

Call bind(db, app, revision) once after creating tables from a trusted model. The adapter checks
each declared table and join table against a fresh projection on the same engine. It compares
columns, defaults, CHECK constraints, keys, foreign key actions, indexes, additional triggers
and, on PostgreSQL, rewrite rules other than the internal `_RETURN` rule.
SQLite inspects sqlite_schema and PRAGMAs against an in-memory database. PostgreSQL locks
the declared tables and uses a temporary projection in a rolled-back savepoint. The comparison
is conservative. Handwritten SQL can be rejected even when equivalent. Unrelated tables,
existing record values, live sequence positions and deployment access policies are outside its scope.

The adapter serializes changes through _entity_state and verifies its revision and snapshot
checksum. It verifies the catalog before every request including retries, then checks the
target catalog before advancing state. A checksum detects accidental edits. Restrict write
access to both journal tables separately. Each accepted request increments the revision once.
The journal stores the SHA-256 of the complete canonical request. Reusing an idempotency
key with a different request fails. An exact retry returns the original operation identity
and a separate live snapshot. For example, replaying the first request after a second change gives

```json
{"replayed":true,"revision":1,"fingerprint":"3:…","currentRevision":2,"currentFingerprint":"3:…"}
```

Use currentRevision and currentFingerprint for the next request. A later change can happen
as soon as the enclosing transaction releases its locks.

## Adopting Draft 2

The Draft 3 reference binding adds a checksum. Sorting options and indexes can also change
the fingerprint of a Draft 2 model. Keep the old package pinned until explicitly upgrading.
Back up the database and pass the exact trusted old document and revision to
`upgrade_binding(db, trusted, revision)` inside a transaction. It compares the complete saved
document and live schema, retains the revision and historical receipts, and returns the new
fingerprint. Regenerate pending plans from this identity. A mismatching physical definition
(for example an enum CHECK with a different value order) requires a reviewed migration first.
There is no automatic upgrade of v1, v2 or older drafts.

ChangeSet v3.0 is strictly non-destructive. It allows additive operations, explicit renames,
safe relaxations and metadata changes. This version intentionally rejects drops, type
conversions, changes of ID strategy and enum changes requiring replacement of an existing
CHECK. These need a separately reviewed data migration and a database-specific plan.
Destructive operations such as dropCollection, dropField and type or idStrategy changes are
reserved for v3.1, together with explicit data-migration plans, and will not break v3.0
compatibility. Application bindings outside Entity, including older
API clients, need their own versioned migration or projection. Opening a model never upgrades it.

## SQLite integer storage

Always pin the implementation revision alongside the model fingerprint. The SQLite projection
checks the stored type for every non-null integer, money, version and integer reference.
Include belongsTo columns and integer endpoints of join tables in the audit. Check IDs
against 1–9007199254740991. New journal tables also constrain revision values.
A database built with weaker column checks can fail catalog
verification even when the logical model has stayed identical. This failure is intentional.

Keep the old adapter available for existing deployments. For an explicit upgrade, stop writes,
back up the database and verify its binding against the pinned adapter. Audit all affected columns
and journal revisions with `WHERE col IS NOT NULL AND typeof(col) <> 'integer'` and validate
their ranges. Resolve invalid values before transfer. Never round fractional values silently.
Rebuild using the new projection in a separate database. Preserve row IDs, sequences, foreign
keys, join rows, application metadata, the verified revision, checksum and operation receipts.
Check the logical export, foreign_key_check, integrity_check, catalog and historical replay
before switching databases. Retain the original for rollback. Neither opening a model nor
applying an unrelated ChangeSet performs this rebuild.
