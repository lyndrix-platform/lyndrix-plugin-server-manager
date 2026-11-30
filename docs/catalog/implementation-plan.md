# Catalog-driven configurator — implementation plan

Companion to the [as-is analysis](as-is-analysis.md). Chapter references: **A1–A17** general
requirements, **B1–B12** corrections and detail requirements, **FIX-01…16** the concrete corrections
of B1.

## Architecture

```
catalog directory (operator-owned)
        │  manifest + registered files
        ▼
strict YAML reader ─► structure ─► references ─► semantics ─► capabilities ─► (catalog tests)
        ▼
immutable catalog snapshot  (id · version · content hash)
        ▼
one evaluation engine  (app/engine, no dependency on the Lyndrix core)
        ├─ normalisation and field domains
        ├─ variant resolution
        ├─ derivations (values, order items)
        ├─ rules (general expression language, templates, legacy short forms)
        ├─ availability windows
        ├─ approvals
        └─ prices
        ▼
REST API · React UI · NiceGUI · ingest · CLI · YAML test runner
```

Design decisions:

- **`app/engine` is a pure library** (PyYAML + standard library). The local check tool and the test
  runner import it without a running core, so operators can validate private catalogs offline.
- **Expressions are YAML data**, never program text of a host language. An optional infix short form is
  parsed into the same node tree. Every operator is registered in one table that is also the source of
  the operator reference; an unknown operator is a catalog error.
- **Named legacy rule types are templates** written in the expression language and shipped with the
  engine. There is no second implementation of a business rule.
- **Three independent properties per check**: outcome (`passed`, `failed`, `needs_input`,
  `requires_approval`, `not_applicable`, `unresolved`), severity and effect on the operation. Technical
  engine errors are reported separately.
- **A snapshot is activated as a whole or not at all.** A failed reload keeps the previous snapshot.
- **One catalog format.** After the as-is analysis the owner decided against keeping the 1.x
  five-file format alive: schema 3 with a manifest is the only format, the shipped examples were
  rewritten, and the [migration guide](migration.md) maps every old concept. Stored data is migrated
  automatically.
- **Catalog releases live in the platform database**, not on one instance's disk: every cluster
  instance activates the same immutable state and earlier states stay loadable by hash.
- **The UI is a renderer.** Forms, widgets, layout, list views and workflows are catalog metadata; the
  NiceGUI configurator and the hard-coded React wizard are gone.

## Phases

| Phase | Content | Requirement chapters | Status |
|---|---|---|---|
| 0 | As-is analysis, plan | — | done |
| 1 | Engine foundation: strict YAML reader with positions, diagnostics, values (missing / empty / unknown / not applicable), decimals and units, time model, expression language with limits, operator registry | A3, A5.3, A7 (time), A13, B8 | done |
| 2 | Catalog system: manifest, registered files and sections, type system, schema files, reference and semantic checks, capabilities, immutable snapshot with content hash, atomic activation, provenance metadata | A2, A13, A14, A17, B4 | done |
| 3 | Product model and evaluation core: dimensions, products, variants, domains (values, intervals, steps, tables, exception ranges), resources, groups and shared resources, rules with scopes, templates, options, derivations, suggestions, operations and windows | A4, A5, A6, A7, B2, B3, B5, B11 | done |
| 4 | Corrections of the existing module: FIX-01…16 are properties of the new engine; the old accessors, handlers and both hard-coded configurators are removed, so no older path remains | B1, B12, final acceptance condition | done |
| 5 | Prices | A8 | done |
| 6 | Service properties and responsibilities as typed catalog objects | A9, B5, B6 | done |
| 7 | Workflows, approvals, deadlines, revision consistency, extension storage | A2.2 (storage), A11, B7, B9, B10 | done |
| 8 | Evaluation service API, result format, export profiles | A12 | done |
| 9 | Metadata-driven UI: form metadata, choices with reasons, generic renderer | A10 | done; type-checked and built, not yet verified in a browser |
| 10 | Catalog tests in YAML, local check tool, synthetic example catalog, blind acceptance suite | A15, A16, B12 | done except the blind acceptance suite (A16) |
| 11 | Documentation set: language and operator reference, units and time semantics, merge rules, API, migration, security concept | A17 | done |

The status column is maintained in [requirement coverage](coverage.md), which lists every chapter with
the implementing module, the tests and the open points.

## Compatibility

1. **Data**: additive columns and tables, idempotent migration of existing rows (`config` from the
   former profile and columns). Nothing is dropped; 1.5 can still read the database.
2. **Events and ingest**: topics, payloads and the ingest routes are unchanged; three workflow topics
   were added.
3. **Catalog**: breaking. A 1.x catalog directory is rejected with a pointer to the migration guide and
   the bundled demo catalog is served until a schema-3 catalog is activated.
4. **REST**: `/validate` and `/catalog/evaluate-combo` are replaced by the configurator routes;
   `GET /catalog` returns a projection instead of the catalog content.

## Out of scope (explicitly)

- Invoicing, settlement of service credits and automatic measurement collection (A8, A9, B6 limit the
  first delivery to configuration, assignment, checking and display).
- New connectors to external systems. Workflow actions combine the predefined safe actions only (A11).
