# Application rules (working draft)

[The example document](../examples/v3/cabinets/rules.json) is optional and travels alongside the
Entity snapshots. Pin its bytes, the [schema](rules.schema.json) and the [value policies](values.json)
together with the application. A rule edit has no effect on the Entity fingerprint or SQL schema.
Review policy changes and recheck stored data before deploying them. This draft has no release tag.

## Binding

Validate the Entity model and the rules document as portable JSON. Select the exact model name
under `models`. Reject missing entries. An empty object opts into format policies only. Resolve each
collection by name and use record keys, including `foreignKey` for belongsTo. Reject unknown keys,
incompatible types or unsupported operations before processing records. Every rule applies, including
any policy selected by the field's format in the top-level `formats` map. Ordering has no effect.
Bind each model in a bundle during CI. A model rename requires an explicit rules update.

| Operation | Meaning |
| --- | --- |
| `value` | Check a present non-null value against the named, pinned JSON Schema in values.json. With `eachProperty`, check that property wherever present in an array of objects. Entity owns required keys. |
| `exactlyOne` | Exactly one listed key has a non-null value in the full row. |
| `lte` | Compare two non-null integer fields as left ≤ right. |
| `acyclic` | Follow a self-referencing belongsTo key to a null root. Reject all cycles. |
| `same` | For the row selected by key, compare its remote foreign key with the local foreign key. Both must reference the same collection. Compare nulls by value. |
| `targetIs` | The referenced row's remote enum must equal the specified option. |

The last two checks skip a null reference. Resolve references by ID and reject missing targets.
Cross-row rules apply to the proposed final state, including affected dependents. Serialize competing
writers or use serializable transactions with retry. For example, two updates of different parents
can each pass a check against an old snapshot and together create a cycle.

## Implementation

Use [cabinet_rules.py](../tools/cabinet_rules.py) as an optional reference implementation.
Supply `--rules PATH` to select your own document. The default uses the five example cabinets.
The stateless write contract covers Entity and value policies only. For create, fill defaults before
row checks. For patch, validate the supplied keys and merge into the current full record first.
Then validate the affected graph inside the write transaction. An import can use a full snapshot.

```sh
python3 tools/cabinet_rules.py examples/v3/cabinets/starter-cms.entity.json \
  --rules examples/v3/cabinets/rules.json --write-contract patch menuItems
```

The sample publishing policies accept ASCII host labels of 1–63 characters without leading or
trailing hyphens. HTTP(S) ports are 1–65535 in canonical decimal notation. The email policy
requires a multi-label domain and covers common ASCII mailboxes. These choices are deliberately
narrow. Applications still need context-specific escaping, authorization and network controls.
