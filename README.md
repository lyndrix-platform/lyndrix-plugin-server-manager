# lyndrix-server-manager

Lyndrix plugin for server inventory and ordering, driven entirely by a YAML catalog: products,
variants, fields, limits, option relations, derived order items, prices, forms, workflows, approvals,
exports and tests are data. The plugin code contains none of them.

## Project structure

```
entrypoint.py            — manifest, lifecycle hooks (pure wiring layer)
app/
  engine/                — the catalog engine: a pure library (PyYAML + stdlib)
    yamlio.py              strict YAML reader with positions
    expr.py                expression language and operator registry
    schema.py, spec.py     catalog schema (source of schemas/v3/*.json)
    loader.py              read → validate → immutable snapshot
    evaluate.py            the evaluation service (choices, checks, derivations, form)
    rules.py, model.py     rule execution, typed values and domains
    pricing.py, workflow.py, export.py
    testing.py, __main__.py  YAML test runner and CLI
  model/                 — SQLAlchemy models, table bootstrap, active catalog store
  controller/            — inventory service, configurator / workflow / approval logic
  api.py                 — REST surface (the only way in for every client)
  ui/widget.py           — dashboard widget
src/ui/                  — React UI, rendered from catalog metadata
examples/                — synthetic demo catalog "Nimbus" incl. its YAML tests
schemas/v3/              — generated JSON Schema files
docs/catalog/            — format, rule language, operators, API, security, migration
tests/                   — pytest suite
```

## The catalog

A catalog is a directory with a manifest (`catalog.yml`) that registers its files and the sections each
may contain. File names carry no meaning. The engine reads it strictly, validates structure, references
and semantics, and activates it as one immutable snapshot — or not at all.

```bash
python -m app.engine check examples --tests     # validate + run the catalog's own tests
python -m app.engine test examples --file my-private-tests.yml
python -m app.engine evaluate examples request.yml
```

The tool needs no running platform and sends nothing anywhere.

At runtime the active catalog is, in this order: the active **release** stored in the platform database
(`POST /catalog/releases`, cluster-wide), a catalog **directory** inside the plugin root (`catalog/`,
git-ignored), or the bundled **demo catalog** in `examples/`.

Start with [docs/catalog/index.md](docs/catalog/index.md).

## One engine

The React UI, the REST API, the catalog tests and the CLI all call the same `Engine`:

- `evaluate` — checks with outcome / severity / effect, missing inputs, approvals, derived values,
  order items, price, orderability
- `form` — the resolved form: layout, widgets, field states, choices with the reasons a choice is not
  available
- `choices`, `normalize`, `diff`, `compare` (two catalog states), `export`

User input and trusted context are separate: the evaluation date, event dates, approvals and group
members come from the database, never from a request.

## Development

```bash
pip install -r requirements-dev.txt
pytest                      # inside a Lyndrix core environment (see tests/conftest.py)
python -m app.engine check examples --tests
npm run build               # React bundle → ui_static/ui_bundle.js

# regenerate the reference files after changing operators or the schema
python -m app.engine operators > docs/catalog/operators.md
python -m app.engine schema schemas/v3
```

Everything in this repository — examples, tests, documentation — uses invented data. Operator catalogs
do not belong here.
