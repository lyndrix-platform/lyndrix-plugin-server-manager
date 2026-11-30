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
- **Catalogs without a manifest run in legacy mode** (schema 1/2, the five known files). Schema 3 is
  opt-in via `catalog.yml`. Changed meanings are bound to the schema version and listed in the
  migration guide.

## Phases

| Phase | Content | Requirement chapters | Status |
|---|---|---|---|
| 0 | As-is analysis, plan | — | done |
| 1 | Engine foundation: strict YAML reader with positions, diagnostics, values (missing / empty / unknown / not applicable), decimals and units, time model, expression language with limits, operator registry | A3, A5.3, A7 (time), A13, B8 | see below |
| 2 | Catalog system: manifest, registered files and sections, type system, schema files, reference and semantic checks, capabilities, immutable snapshot with content hash, atomic activation, provenance metadata | A2, A13, A14, A17, B4 | see below |
| 3 | Product model and evaluation core: dimensions, products, variants, domains (values, intervals, steps, tables, exception ranges), resources, groups and shared resources, rules with scopes, templates, options, derivations, suggestions, operations and windows | A4, A5, A6, A7, B2, B3, B5, B11 | see below |
| 4 | Corrections of the existing module: FIX-01…16 on the legacy accessors, legacy rule types as templates, one evaluation path for `/validate`, the matrix verdict and the configurators | B1, B12, final acceptance condition | see below |
| 5 | Prices | A8 | see below |
| 6 | Service properties and responsibilities as typed catalog objects | A9, B5, B6 | see below |
| 7 | Workflows, approvals, deadlines, revision consistency, extension storage | A2.2 (storage), A11, B7, B9, B10 | see below |
| 8 | Evaluation service API, result format, export profiles | A12 | see below |
| 9 | Metadata-driven UI: form metadata, choices with reasons, generic renderer | A10 | see below |
| 10 | Catalog tests in YAML, local check tool, synthetic example catalog, blind acceptance suite | A15, A16, B12 | see below |
| 11 | Documentation set: language and operator reference, units and time semantics, merge rules, API, migration, security concept | A17 | see below |

The status column is maintained in [requirement coverage](coverage.md), which lists every chapter with
the implementing module, the tests and the open points.

## Compatibility rules

1. A directory without `catalog.yml` is a legacy catalog. Its five files, keys and rule types keep
   their meaning.
2. Corrections that are pure defects apply in every mode and are reported loudly:
   duplicate ids, unknown rule types, rules without id, overlapping matrix rows, contradictory OS
   mapping, invalid references in an input.
3. Corrections that would change the meaning of valid legacy content (for example an explicitly empty
   allow-list) apply from schema 3; in legacy mode the old meaning stays and a catalog warning names
   the affected entry.
4. Persistence changes are additive and idempotent. Existing records are not rewritten; a record
   without extension data is evaluated as before.

## Out of scope (explicitly)

- Invoicing, settlement of service credits and automatic measurement collection (A8, A9, B6 limit the
  first delivery to configuration, assignment, checking and display).
- New connectors to external systems. Workflow actions combine the predefined safe actions only (A11).
