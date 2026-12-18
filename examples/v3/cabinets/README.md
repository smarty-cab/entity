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
  target is an application rule.
- **Restaurant and mini PIM.** `orderItemModifiers` is an explicit collection with two `belongsTo`
  fields and a price snapshot, because a `manyToMany` set cannot carry price or quantity.
  `dishes.modifierGroups` is a plain set and stays `manyToMany`. Reservation times use `datetime`
  (venue wall time); audit fields use `timestamp` (UTC).
- **Link-in-bio with invites.** Referral chains use self references: `profiles.invitedBy` and
  `invites.parentInvite`. `invites` is `versioned`, so redeeming a code can use optimistic
  concurrency. Comparing `usedCount` with `maxUses` and checking `expiresAt` are application rules.
- **Modular CRM.** Organizations, contacts and staff are shared by leads, inquiries, deals,
  projects, tasks and tickets. `deals.stage` points to `pipelineStages`; restricting a deal to a
  sales pipeline is an application rule. Chat stores channels, members and messages only. Live
  delivery (WebSocket or SSE), presence and notifications belong to the runtime shell.
- **Smart home and Home Lab.** Entity stores the registry and desired state: devices with a unique
  `externalKey`, capabilities, `desiredState` and the last `reportedState`, automation triggers and
  actions, hosts, services with desired power state and health, alerts, incidents and events.
  Hardware and infrastructure drivers (MQTT, Zigbee, Home Assistant, Incus, SSH), live telemetry
  and the automation executor are adapters outside Entity.

## Known limits shown by these models

- `format` (`slug`, `email`, `url`, `color`) is a semantic hint; the reference validator checks
  only the type and length.
- Entity v3 has no numeric bounds, cross-field checks (`usedCount <= maxUses`), conditional
  references or exclusive-choice constraints. Keep these in the application or rules layer.
- `json.schema` supports a closed keyword subset without `minimum`, `pattern`, `format` or `oneOf`,
  so values such as ports, weekdays or times inside JSON documents are only type checked.
- A `currencyField` enum is declared per collection, so the currency catalog repeats in each
  collection that stores money.
- `decimal` is stored as TEXT; numeric ordering needs a decimal comparator.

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
