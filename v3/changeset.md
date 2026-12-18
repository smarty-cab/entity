# Model identity and ChangeSet v3 (draft)

## Canonical bytes

Validate the model first. Make a copy and remove only the following properties.

| Location | Remove |
| --- | --- |
| root | the optional verified $schema |
| collection | title, false timestamps/versioned/singleton, empty indexes |
| field | title, false required/nullable/unique, minLength equal to zero |
| enum option | label |
| index | false unique |

Keep array order. Preserve every member of schema and default, including names like required,
title and label. Sort **all** object keys recursively in Unicode scalar order (equivalently,
lexicographic UTF-8 bytes). No Unicode normalization. Use compact JSON without spaces or a
trailing newline. Encode strings as JSON.stringify does, with only quote, backslash and control
characters escaped. Use the short escapes for backspace, tab, line feed, form feed and carriage
return, otherwise lowercase four-digit Unicode escapes for U+0000–001F. Write integers in
base 10 without leading zeros, zero as 0. Encode as UTF-8 without a BOM.

The fingerprint is `3:` and the lowercase hex SHA-256 of those bytes.
[The vector](conformance/fingerprint.json) deliberately tests ordering where default JavaScript
UTF-16 ordering differs. [Python](../tools/entity.py) and [TypeScript](../interop/fingerprint.ts)
implement the algorithm independently. The TypeScript implementation assumes already validated
input. This is a model identity. Pin the release separately using SHA256SUMS.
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
sequentially on a copy, validating after each one. Require a changed model and an exact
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
| relaxField | collection and field names with required=false and/or a larger maxLength. Omission still follows the create rules. |

The preview prints SQL statements without transaction or journal handling. The reference
[Python adapter](../tools/changeset.py) accepts sqlite3 and psycopg 3 connections in a dedicated
database or schema. Call bind(db, app, revision) once immediately after creating tables from
that model. Binding trusts the supplied snapshot and does not introspect an arbitrary database.
Use apply(db, change) inside the application's transaction. Commit the outer transaction to
persist the result. Never execute just the preview as a substitute for applying the contract.

The adapter serializes on _entity_state, stores the model and revision, and records an
idempotencyKey with the SHA-256 of the entire canonical request in _entity_changes. A retry
with the same key and same body returns the original receipt (revision, fingerprint).
A different body using that key fails. The revision increments once per accepted transition.
On failure roll back schema, rows, model and receipt together. SQLite also runs foreign_key_check.
Both engines support direct renames for this subset. Indexes affected by renames are regenerated.

This version intentionally rejects drops, type conversions, changes of ID strategy and enum
changes requiring replacement of an existing CHECK. These need a separately reviewed data
migration and a database-specific plan. Application bindings outside Entity, including older
API clients, need their own versioned migration or projection. Opening a model never upgrades it.
