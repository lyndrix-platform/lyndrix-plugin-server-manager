# Lyndrix Server Manager

Server inventory with a fully catalog-driven configurator: products, limits, option relations, prices,
forms, workflows, approvals and exports are YAML, evaluated by one engine.

- **Repository:** [https://github.com/lyndrix-platform/lyndrix-plugin-server-manager](https://github.com/lyndrix-platform/lyndrix-plugin-server-manager)
- **Platform docs:** [Lyndrix Core](https://docs.lyndrix.eu) · [Plugin ecosystem](https://docs.lyndrix.eu/ecosystem/)

## Features

- Inventory of servers with ingest from other systems, maintenance badge and event-bus hooks
- A configurator whose steps, fields, widgets and choices come from the catalog
- Rules in a declarative expression language with explicit results (passed, failed, needs input,
  requires approval, not applicable, unresolved)
- Price estimates, derived order items, workflows with approvals and deadlines, export profiles
- Catalog tests in YAML and an offline check tool
- Immutable catalog releases, activated cluster-wide as a whole

## Installation

Install **Server Manager** from the Lyndrix **Plugin Manager**, or declare it for
reconciliation on boot via `LYNDRIX_PLUGINS_DESIRED`:

```text
https://github.com/lyndrix-platform/lyndrix-plugin-server-manager
```

A fresh installation serves the bundled synthetic demo catalog. See [Usage](usage.md),
[Configuration](configuration.md) and the [catalog documentation](catalog/index.md).
