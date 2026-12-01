# The demo catalog "Nimbus"

`examples/` is the catalog the plugin serves until an operator catalog is activated. It is a
reference: every capability of the engine is used once, in a small but coherent offer. All products,
names, numbers and prices are invented.

The catalog is usable on any day — the windows of the current products are open-ended — and its tests
are deterministic: they pass a fixed `evaluation_date` (1 June 2026, a Monday) and never use "today".

```bash
python -m app.engine check examples     # structure, references, semantics
python -m app.engine test examples      # 117 catalog tests
```

## The offer in one page

| | Virtual server | Atlas rack server |
|---|---|---|
| Kind | freely sized, three variants by service class | fixed bundles `atlas-1-compute`, `atlas-2-memory` |
| Service classes | Bronze (phase-out), Silver (default), Gold | Silver (default), Gold |
| High availability | HA pair **or** application cluster | application cluster only |
| Operations | new server, change, decommission | new server, change (memory only grows), decommission |
| Price list | `list-2025` (superseded), `list-2026` (current) | `list-atlas` (no window) |

### Service classes

| Class | Includes | Presupposes | Not offered |
|---|---|---|---|
| Bronze | nothing; monitoring can be added and is charged | — | HA pair, Reef Container OS, Atlas hardware; new orders end on 30 June 2027 |
| Silver | monitoring | — | — |
| Gold | monitoring, managed patching, basic backup (virtual server) — covered by the Gold surcharge | redundancy: HA pair or application cluster (virtual), application cluster (Atlas) | — |

Where this is written down:

- *includes* — derivations `derive-class-monitoring`, `derive-gold-patching`, `derive-gold-backup`
  (`rules.yml`); the price lists charge an included service only where the class does not include it.
- *presupposes* — rules `vs-gold-needs-redundancy` and `atlas-gold-needs-cluster`. Redundancy costs
  money, so it is never added silently: the rule fails with `REDUNDANCY_REQUIRED` and the HA pair asks
  for an explicit confirmation of the doubled resources.
- *not offered* — option `available` (HA pair), `compatibility` (`reef-needs-monitoring`,
  `atlas-no-bronze`) and the window `sales-bronze` on the variant `vs-basic`.

High availability exists in exactly one form per server: the HA pair is a standby instance the platform
runs (compute, memory and storage are ordered and charged twice, plus a coordination fee); an
application cluster is a group of servers that back each other up (field `cluster`, checked together,
one shared volume per cluster). The HA pair is therefore not available to cluster members.

### Life of a server

One workflow (`order-flow`), three paths — a transition names the operations it belongs to:

| Operation | Path | Who |
|---|---|---|
| New server | draft → review → reserved (expires after 10 business days) → ordered → in operation | requester submits, reviewer reserves, order desk orders (budget release on file) and confirms provisioning |
| Change | draft → review → in operation | requester submits, reviewer approves and applies |
| Decommission | draft → review → decommissioned | requester submits and acknowledges the data deletion, reviewer confirms; the request can be withdrawn |

A new configuration has the status *Planned* until the workflow reaches a lifecycle state.

## Where each capability is shown

| Capability | Where | What to look at |
|---|---|---|
| Manifest, registered files, required capabilities | `catalog.yml` | `files`, `requires`, `limits` |
| Units and dimensions | `base.yml` → `units` | vCPU and core are different dimensions on purpose |
| Formats, calendars, events | `base.yml` | `host-label`, `business` calendar with holidays, three events |
| Time windows | `base.yml` → `windows` | open-ended (`sales-gen2`), expiring (`sales-bronze`), consecutive (`prices-2025` / `prices-2026`), relative to an event (`introductory-period`) |
| Parameters with provenance and contradicting sources | `base.yml` → `parameters` | `max_ram_per_vcpu` (resolved), `burst_credit_limit` (deliberately open) |
| Roles mapped to platform permissions | `base.yml` → `roles` | requester, reviewer, capacity manager, order desk |
| Statuses | `base.yml` → `statuses` | `initial`, `terminal` |
| Dimensions | `model.yml` → `dimensions` | `os-family`, `service-class` |
| Types and typed objects | `model.yml` → `types`, `objects` | storage tiers, one service level per class, backup policies |
| Tables | `model.yml` → `tables` | `vm-sizing` (range × set), `dimm-population` |
| Definitions | `model.yml` → `definitions` | `total_disk_capacity`, `disk_tiers` |
| Options and option relations | `model.yml` → `options`, `option_groups` | `requires`, `excludes`, `replaces`, `coupled_with`, `available`, group `at_most_one` |
| Product inheritance | `products/virtual-server.yml` → `server-base` | common fields of all server products |
| Field types and widgets | `products/*.yml` | string with format, ref, enum by dimension, integer with discrete domain, quantity, list of objects, ref into a list, boolean, date, computed |
| Domains | `vcpu` (values), `ram` (interval with step and an exception that needs approval), `dimm_count` | |
| Conditional fields | `key_reference` | `visible`, `required`, `when_hidden: clear`, classification |
| Variants | `vs-basic`, `vs-standard`, `vs-premium`; `atlas-1-compute`, `atlas-2-memory` | `match`, variant `availability`, `fixed`, `defaults`, `variant_selection` |
| Bundles | `products/physical-server.yml` | `composition: bundle` |
| Compatibility | `reef-needs-monitoring`, `atlas-no-bronze` | `deny` with a message |
| Conditionally assigned objects | `objects.service_level` of both products | `{id, when}` |
| Rules: assertion, steps, `for_each`, `let`, `expose`, suggestions | `products/*.yml`, `rules.yml` | `vs-system-disk-size`, `atlas-population`, `vs-one-system-disk` |
| Rule templates | `std.matrix`, `std.count`, `std.count_distinct`, `std.ratio`, `std.unchanged`; own template `label-prefix` | `rules.yml` → `templates` |
| Recommendations | `vs-memory-recommendation`, `name-prefix-in-production`, `gold-in-production` | reported, never blocking |
| Group rules | `vs-cluster-same-os`, `cluster-same-class`, `cluster-size` | `members` |
| Rules for a change | `vs-no-downsize-disks`, `vs-os-unchanged`, `atlas-platform-unchanged`, `atlas-memory-only-grows` | `$existing`, `applies_to.operations` |
| Unresolved basis | `burst-credit-limit` | stays unresolved, no value is picked |
| Derivations | `rules.yml` → `derivations` | derived values, order items, added options, confirmation, shared resource |
| Operations | `process.yml` → `operations` | `from_states`, `purposes`, `approvals`, `requires_existing`, `exports` |
| Prices | `prices.yml` | flat, per unit, graduated, volume with included quantity and minimum charge, usage estimate, shared item, surcharge, discount, rounding per line / per total, price by operation |
| Approval types | `process.yml` → `approval_types` | internal decision with validity, external evidence, acknowledgement with self-approval |
| Workflow | `process.yml` → `workflows` | states with expiry, transitions per operation, `requires`, `recheck`, `lock`, `record_events`, `confirm`, actions |
| Deadlines | `delivery` (settled by `provisioning_completed`), `data-deletion` | `starts_on`, `ends_on`, business days |
| Forms and hints | `ui.yml` → `forms` | steps, groups, columns, widgets, `help` on step, group and field, confirmations, result sections |
| Views | `ui.yml` → `views` | list with search and filters, detail sections |
| Export profiles | `exports.yml` | CSV per order item, JSON document without confidential fields, grouped YAML list |
| Catalog tests | `tests/evaluation.yml`, `tests/process.yml`, `tests/catalog.yml`, `tests/paths.yml` | evaluation, choices, workflow, export and catalog-patch tests |

## Test files

| File | Content |
|---|---|
| `tests/evaluation.yml` | single evaluations: fields, domains, rules, options, time, prices, bundles |
| `tests/process.yml` | workflow, approvals, deadlines, exports |
| `tests/catalog.yml` | the catalog itself: patches that must be rejected |
| `tests/paths.yml` | every product path once: service classes of both products, what the form offers, and the life cycle of a virtual server and an Atlas server from the first draft over a change to the decommissioning |
