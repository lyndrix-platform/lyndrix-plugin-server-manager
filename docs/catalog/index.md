# Catalog-driven configurator

From release 2.0 the Server Manager is a declarative configuration platform. Everything an operator
changes over time is YAML in a catalog — the plugin code contains no product, no limit, no price and no
form.

```
catalog (operator-owned YAML)
        │  manifest + registered files
        ▼
read strictly → structure → references → semantics → capabilities → (catalog tests)
        ▼
immutable catalog snapshot  (id · version · content hash)
        ▼
one evaluation engine
        ├─ choices and their reasons
        ├─ technical validation
        ├─ orderability and missing inputs
        ├─ derived values and order items
        ├─ prices
        ├─ approvals
        └─ exports
        ▼
React UI · REST API · ingest · CLI · YAML tests
```

## What is YAML

| You want to … | Section | Read |
|---|---|---|
| add a product, a variant, a field | `products`, `dimensions`, `types` | [Catalog format](catalog-format.md) |
| limit sizes, counts, combinations | field `domain`, `tables`, `rules` | [Rule language](rule-language.md) |
| relate options to each other | `options`, `option_groups` | [Catalog format](catalog-format.md) |
| derive values or order items | `derivations` | [Catalog format](catalog-format.md) |
| control when something can be ordered or changed | `windows`, `operations` | [Units and time](units-and-time.md) |
| price it | `price_lists` | [Catalog format](catalog-format.md) |
| describe service levels, backup, responsibilities | `types` + `objects` | [Catalog format](catalog-format.md) |
| lay out the wizard and the list | `forms`, `views` | [Catalog format](catalog-format.md) |
| define the order process and approvals | `workflows`, `approval_types`, `roles` | [Catalog format](catalog-format.md) |
| export | `exports` | [Catalog format](catalog-format.md) |
| prove it works | `tests` | [Tests and tools](tests-and-tools.md) |

What stays code: new *kinds* of capability — a new operator, a new widget, a new export format, a
connector to an external system. Those are versioned engine features; a catalog names the ones it needs
in `requires` and is refused by an engine that lacks one.

## Start

```bash
# validate the bundled demo catalog and run its tests — no platform needed
python -m app.engine check examples --tests

# copy it, adapt it, check it
cp -r examples catalog
python -m app.engine check catalog
python -m app.engine test catalog
```

Then activate it: either leave it in `catalog/` (single instance, development) or store it as a release
in the platform database with `POST /catalog/releases` (every cluster instance serves the same state;
see [API](api.md)).

## Documents

- [Catalog format](catalog-format.md) — manifest and every section
- [The demo catalog "Nimbus"](demo-catalog.md) — the bundled reference catalog in `examples/`
- [Rule language](rule-language.md) — expressions, outcomes, templates, limits
- [Operator reference](operators.md) — generated from the engine
- [Units and time](units-and-time.md)
- [Tests and tools](tests-and-tools.md) — CLI and YAML test runner
- [API](api.md)
- [Security and permissions](security.md)
- [Migration to 2.0](migration.md)
- [Requirement coverage](coverage.md), [as-is analysis](as-is-analysis.md), [implementation plan](implementation-plan.md)
- JSON Schema files: `schemas/v3/` (generated with `python -m app.engine schema schemas/v3`)
