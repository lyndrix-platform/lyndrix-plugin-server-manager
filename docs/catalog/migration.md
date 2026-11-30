# Migration to 2.0 (catalog schema 3)

Release 2.0 replaces the five fixed catalog files of 1.x with a manifest-based catalog and one
evaluation engine. This page covers what happens to **stored data** on upgrade and how an **existing
catalog** is rewritten.

## Stored data

Nothing has to be done by hand. On the first start after the upgrade the plugin

1. adds new columns to `server_manager_servers` (`config`, `config_schema`, `revision`,
   `catalog_version`, `catalog_hash`, `workflow_state`, `workflow_entered_at`, `lifecycle`,
   `evaluation`, `created_by`) and creates three tables (`server_manager_catalog_releases`,
   `server_manager_approvals`, `server_manager_history`);
2. gives every existing server a `config`: the former free-form `hardware_profile` plus the former
   fixed columns under plain names (`server_type`, `os_family`, `os_version`, `service_class`,
   `os_type`).

The migration is additive and idempotent: no column is dropped or rewritten, rows that already have a
`config` are not touched, it runs in short committed batches under the platform's bootstrap lock, and a
second run (or a second cluster instance) is a no-op. `hardware_profile` and the old columns keep their
values, so ingest sources and event consumers are unaffected.

Migrated servers have no `workflow_state` and no product from the new catalog. They stay visible in the
inventory. To manage one with the configurator, declare a product whose fields use the migrated names
(or rename them in a one-off script) and save it once.

From 2.0 on a new catalog field never needs a schema change: field values live in `config`.

Rolling back to 1.5 is possible without touching the database — 1.5 ignores the added columns and
tables.

## Catalog

The 1.x format (`hardware.yml`, `environments.yml`, `profiles.yml`, `products.yml`, `settings.yml`) is
**not read any more**. A directory without `catalog.yml` is rejected with `MANIFEST_MISSING`, and the
bundled demo catalog is served until a valid catalog is activated. This was a deliberate decision: the
old format could not express the difference between "missing", "empty" and "unrestricted", and several
of its meanings depended on file order.

### Where things went

| 1.x | Schema 3 |
|---|---|
| file name decides the meaning | `catalog.yml` registers files and the sections each may contain |
| `settings.yml` → `server_statuses` | section `statuses` |
| `environments.yml` → providers / stages | section `environments` (`group` = former provider) |
| `settings.yml` → `os_types`, `os_variants` per product | a `dimensions` entry, referenced by an `enum` field |
| `hardware.yml` → option lists | typed `objects` (or `enum` values) referenced by `ref` fields |
| `products.yml` → `server_products` | section `products` with declared `fields`, `variants`, `options` |
| `service_classes` | a `dimensions` entry plus typed `objects` for the service properties |
| `allowed_*_ids` | the `source.where` of a `ref` field, or a field `domain` |
| `resources.vcpu_ram_matrix` | a `tables` entry used by the `std.matrix` template |
| `ram_step_gb` | `domain.intervals[].step` |
| `ram_special_max_gb` | `domain.exceptions[]` with its own `when` and an `approval` |
| `profiles.yml` → tile lists (`ram_steps_gb`, `vcpu_tiles`, …) | field `presets` and `widget: tiles` |
| `profiles.yml` → `features`, UI limits | field `visible` / `editable`, `domain`, `forms` |
| named rule types (`*_minimum`, `*_maximum`, `vcpu_ram_ratio`, `storage_count_limit`, …) | `rules` using the `std.*` templates or plain expressions |
| `combination_rules[].rule` (Python-syntax text) | `assert` (YAML operators or `{expr: "…"}`) |
| `combination_rules[].required_fields` | field `required` (constant or expression) |
| `order_workflow`, `requires_approval` labels | sections `workflows` and `approval_types` |

### Meanings that changed — on purpose

Each row is a defect of the old module; the new behaviour is covered by tests (`tests/` and
`examples/tests/`).

| Topic | 1.x | Schema 3 |
|---|---|---|
| Empty allow-list | same as "no restriction" | `domain: {values: []}` allows nothing; no `domain` means unrestricted |
| Unknown product | no restriction, no error | check `product` fails with `UNKNOWN_PRODUCT`; no product at all is `PRODUCT_REQUIRED` |
| Duplicate ids | last definition wins in lookups, both listed | `DUPLICATE_ID`, the catalog is not activated |
| OS family → OS type | first product in file order | one definition per dimension value; a duplicate is rejected |
| Caller-supplied OS type next to the OS family | independent, could contradict | there is one input field; inventory columns are derived from it (`bind`) |
| Overlapping matrix rows | first row wins | `AMBIGUOUS_TABLE` unless `on_overlap: priority` with distinct priorities |
| Matrix ranges | expanded to a list of every value | kept as intervals; choices are never enumerated from a range |
| Value outside every tier / row | not checked | explicit failure (`NO_MATCHING_ROW`) |
| Missing matrix, missing input, unknown product, invalid combination | one status `unknown` | `not_applicable`, `needs_input`, `UNKNOWN_PRODUCT`, `failed` |
| Exception limit | one number for the whole product | exception with its own condition; other combinations stay closed |
| Unknown rule type | silently no violation | `UNKNOWN_OPERATOR` / `UNKNOWN_REFERENCE`, the catalog is not activated |
| Rule without id | HTTP 500 when the rule fires | `MISSING_KEY` when the catalog is loaded |
| Rule filter (`applies_to_types`, `applies_to_os`) | differed between profile and product rules | one `applies_to` for every rule, derivation and price item |
| What a count rule counts | decided by the server type | the rule names the list (`std.count`) or the distinct field (`std.count_distinct`) |
| List entry without its reference | dropped from counts and sums | reported (`REQUIRED` / `INVALID_REFERENCE`); a sum over it stays open |
| Limit `0` / value `0` | treated as "not set" | a number; "not set" is a missing key |
| Catalog getters | handed out the cached dicts | the active snapshot is immutable |
| Reload | file by file, a broken file became empty | all or nothing; a rejected reload keeps the previous catalog |
| Missing input | rule skipped = passed | `needs_input`; nothing is orderable while a check is open |

### Steps

1. Copy `examples/` as a starting point and write `catalog.yml`.
2. Move the content section by section using the table above. Start with `units`, `dimensions`,
   `environments`, `statuses`, then one product with its fields.
3. Run `python -m app.engine check <dir>` until the catalog is accepted. Every diagnostic names the
   file, the line and the field path.
4. Write YAML tests for the limits you rely on (just below, on, just above) and run
   `python -m app.engine test <dir>`.
5. Preview the effect on stored servers with `POST /catalog/check`, then store and activate the catalog
   as a release (`POST /catalog/releases`).

See [catalog format](catalog-format.md), [rule language](rule-language.md) and
[tests and tools](tests-and-tools.md).

## Schema versions

`schema_version` in the manifest is checked against the versions the engine supports (currently `3`).
A catalog that asks for another version or for an engine capability the installed plugin does not have
(`requires`) is rejected with a readable error; it is never loaded partially. A later schema version
will come with its own migration notes and — where a meaning changes — a new version number, so an
unchanged catalog keeps its behaviour.
