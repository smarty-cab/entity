# Reference cabinet models (Entity v3)

Five reference application models for Entity v3 (Release Candidate). Each file is a complete
model that validates against `urn:smarty-cab:entity:3` and maps to one table per collection.
They are examples, not a product catalog: workflow, access policies, views, public projections
and runtime integrations stay outside Entity.

| Model | Domain | Modules in the data layer |
| --- | --- | --- |
| [starter-cms.entity.json](starter-cms.entity.json) | Starter CMS: blog, corporate site and shop | settings, media, content (pages, posts, tags, categories, comments), menus, leads, catalog, orders |
| [restaurant-pim.entity.json](restaurant-pim.entity.json) | Restaurant owner cabinet and mini PIM | venue settings, menu and dishes, modifiers, ingredients and recipes, tables, reservations, orders |
| [linktree-invites.entity.json](linktree-invites.entity.json) | Link-in-bio platform with invites and referrals | platform settings, profiles, links, blocks, invites, redemptions, click events |
| [modular-crm.entity.json](modular-crm.entity.json) | Modular CRM | crm, workflow (pipelines, stages, tasks, projects), support (tickets), chat data |
| [smarthome-homelab.entity.json](smarthome-homelab.entity.json) | Smart home and Home Lab control | rooms, device registry and desired state, automations, hosts, services, alerts, incidents, event log |

## Boundaries

- **Starter CMS.** Orders snapshot SKU, title, currency and unit price in `orderItems`, and keep
  the product reference nullable with `setNull`, so catalog edits do not rewrite history.
  `menuItems` link to a page, post or category, or carry a plain `href`; choosing exactly one
  target is an application rule. Referenced targets use restrict so a delete cannot silently
  leave the link empty. Reassign or remove the menu item first.
- **Restaurant and mini PIM.** `orderItemModifiers` is an explicit collection with two `belongsTo`
  fields and a price snapshot, because a `manyToMany` set cannot carry price or quantity.
  `dishes.modifierGroups` is a plain set and stays `manyToMany`. Reservation times use `datetime`
  (venue wall time); audit fields use `timestamp` (UTC).
- **Link-in-bio with invites.** Referral chains use self references: `profiles.invitedBy` and
  `invites.parentInvite`. `invites` is `versioned`, so redeeming a code can use optimistic
  concurrency. The example rules check `usedCount <= maxUses`. The redemption handler must also
  check expiry and active status and atomically update the counter with the redemption.
- **Modular CRM.** Organizations, contacts and staff are shared by leads, inquiries, deals,
  projects, tasks and tickets. A deal names both its pipeline and its stage. The example rules
  require a sales pipeline and a stage within that same pipeline. Chat stores channels, members and messages only. Live
  delivery (WebSocket or SSE), presence and notifications belong to the runtime shell.
- **Smart home and Home Lab.** Entity stores the registry and desired state: devices with a unique
  `externalKey`, capabilities, `desiredState` and the last `reportedState`, automation triggers and
  actions, hosts, services with desired power state and health, alerts, incidents and events.
  Hardware and infrastructure drivers (MQTT, Zigbee, Home Assistant, Incus, SSH), live telemetry
  and the automation executor are adapters outside Entity.

## Applying the example policies

These are sample policies for these five models. Pin them separately from Entity fingerprints.
The [rule document](rules.json) selects policies by model, collection and record key.
The [working draft](../../../rules/) defines binding and evaluation. The
[reference module](../../../tools/cabinet_rules.py) runs without a builder. A port can use
the [field cases](field-cases.json) and [relationship tests](../../../tools/test_cabinets.py).

1. Validate the model. Use `cabinet_rules.write(app, collection, input, current=None)` for a
   create. Supply the stored full read row as `current` for a patch. The function checks
   the result after filling defaults or merging changes and returns the explicit write values.
   Profile rules cover slugs, basic ASCII mailbox syntax, hex colors, stock and quantity signs,
   modifier limits, invitation counts and exactly one menu destination. For HTTP links the
   policy accepts lowercase http/https schemes. Menu links also allow site-root paths.
   Reject whitespace, backslashes, protocol-relative links and active schemes. Apply normal
   HTML escaping, redirect and network access policies separately.
2. Assign IDs and system fields. Check the proposed final rows with
   `cabinet_rules.check_snapshot(app, snapshot)` in the same transaction before commit.
   The input maps collection names to arrays of full read rows with their referenced rows.
   Omitted collections count as empty. Include affected dependents when changing a parent,
   stage or pipeline. For imports use the whole snapshot. The checker rejects missing targets,
   cycles in each example self-reference, cross-menu parents, cross-post or cross-channel
   replies and inconsistent deal stages. It complements database uniqueness and foreign keys.
   Use serialized writes or serializable transactions with retry to prevent concurrent edits
   from introducing a cycle or racing a counter. Read-time validation alone cannot enforce this.
3. The field-local portion is also available as a Go/Rust/TypeScript write contract. Run the
   row and relationship checks separately after decoding. SQLite and PostgreSQL enforce
   scalar integer bounds. Nested JSON checks include ISO weekdays 1–7, HH:MM local times,
   ports 1–65535 and an optional IPv4 `hostIp` on a service port.
4. The singleton settings currency enum owns the catalog for each example that uses money.
   Edit its options and run the explicit sync command below to regenerate local enum options
   in place. Standalone snapshots contain the expanded enums. CI fails on divergence.
   Review affected data and plan a migration before deploying a changed catalog.
5. Sort decimal values using `entity.decimal_order(connection, field, engine)` before LIMIT.
   Plain TEXT order puts 10.000 before 2.500. Floating point can collapse adjacent values.

These snapshots target new databases. For a prior checkout pin the original model, backfill
`deals.pipelineId` from the stage, audit sales membership, menu targets, cycles, quantities,
JSON documents and weekday conventions, then migrate constraints explicitly. No automatic
upgrade of an existing installation is implied.

```sh
python3 tools/cabinet_rules.py examples/v3/cabinets/starter-cms.entity.json --write-contract patch menuItems
python3 tools/cabinet_rules.py examples/v3/cabinets/modular-crm.entity.json --snapshot snapshot.json
python3 tools/cabinet_rules.py examples/v3/cabinets/restaurant-pim.entity.json --sync-currencies
```

## Validate

```sh
for f in examples/v3/cabinets/*.entity.json; do
  python3 tools/entity.py "$f"
  python3 tools/entity.py "$f" --fingerprint
  python3 tools/entity.py "$f" --sql sqlite
  python3 tools/entity.py "$f" --sql postgres
done
python3 tools/check.py --interop --postgres
```

`tools/check.py` validates every model in this folder, creates its tables in SQLite and, with
`--postgres`, PostgreSQL, runs `bind()` with the schema drift check, and compares Python and
TypeScript fingerprints (with `--interop`) and generic Go, Rust and TypeScript read codecs
(with `--interop`).
