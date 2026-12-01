# Tests and tools

A catalog is data, and data is tested like code. The engine ships a command line tool and a YAML test
runner. Both work **offline, without the Lyndrix core and without a database**: nothing is sent
anywhere, so private catalogs can be validated and tested on a workstation or in CI.

## Contents

- [The command line](#the-command-line)
- [A first catalog](#a-first-catalog)
- [Test files](#test-files)
- [Test kinds](#test-kinds)
- [How numbers are compared](#how-numbers-are-compared)
- [Private test files](#private-test-files)
- [Tests as an activation gate](#tests-as-an-activation-gate)
- [Writing a boundary test](#writing-a-boundary-test)
- [JSON output for CI](#json-output-for-ci)

## The command line

Run from the plugin's root directory (or with it on `PYTHONPATH`). Python 3.11 (the version the examples on
this page were run with) and PyYAML are enough.

```
python -m app.engine [--json] <command> ...
```

| Command | What it does | Exit code |
|---|---|---|
| `check <dir> [--tests]` | Load and validate the catalog; print warnings; with `--tests` also run its YAML tests. | 0 valid (and tests pass), 1 rejected or a test failed |
| `test <dir> [--file F]... [--id T]...` | Run the YAML tests of the catalog, plus the tests of every extra file, optionally only the named ids. | 0 all passed, 1 otherwise |
| `evaluate <dir> <request.yml>` | Evaluate one request and print the result document as JSON. | 0 (a rejected catalog: 1); an invalid *configuration* is still exit 0 |
| `compare <dirA> <dirB> <request.yml>` | Evaluate one request against two catalog states and print what differs. | 0 (a rejected catalog: 1) |
| `operators` | Print the operator reference as Markdown (the source of [operators.md](operators.md)). | 0 |
| `schema <outdir>` | Write the JSON Schema files. | 0 |

A problem with an input file is reported and answered with exit code 1, never with a stack trace:
an `--id` that names no test (`error: no test with id nope`), a request file that is not a mapping
(`error: ValueError: 'notamap.yml' must contain a mapping (product, operation, values, context)`), a file
that does not exist (`ERROR FILE_UNREADABLE missing.yml: cannot read file: FileNotFoundError`).

`--json` is a global option and must come **before** the command. It makes `check` and `test` print one
JSON document (see [JSON output](#json-output-for-ci)); `evaluate` and `compare` always print JSON.

All outputs below were produced by the commands shown, on the catalog of the next section.

```
$ python -m app.engine check my-catalog
catalog 'tiny' version 1 is valid (0 warning(s), hash 130e16e38722)
```

A catalog that cannot be loaded prints every diagnostic and exits with 1:

```
$ python -m app.engine check nonexistent
ERROR DIRECTORY_MISSING <catalog>: catalog directory does not exist

catalog rejected: 1 error(s)
```

Each diagnostic line is `SEVERITY CODE file:line (path): message`; the codes are listed in
[Catalog format](catalog-format.md#diagnostics). Warnings (such as `UNRESOLVED_CONFLICT`) are printed by
`check` and do not make it fail.

`evaluate` takes the same request the API takes, plus the context a test would set:

```yaml
# request.yml
product: vm
operation: create
values:
  name: web-1
  cpu: 4
  ram: 8 GiB
context:
  evaluation_date: 2031-06-01
```

```
$ python -m app.engine evaluate my-catalog request.yml | head -n 32
{
  "catalog": {
    "id": "tiny",
    "version": "1",
    "hash": "130e16e387222880bdeddf57a6ec0be5c42e01d86011b6734679733992f00523",
    "schema_version": 3,
    "mode": "demo"
  },
  "revision": "131cb02981e0268632d22a74109b4525",
  "product": "vm",
  "variant": null,
  "operation": "create",
  "context": {
    "evaluation_date": "2031-06-01",
    "lifecycle_state": null,
    "actor": null
  },
  "completeness": "complete",
  "orderable": true,
  "blockers": [],
  "summary": {
    "passed": 6
  },
  "values": {
    "name": "web-1",
    "cpu": 4,
    "ram": {
      "value": 8,
      "unit": "GiB"
    },
    "tier": "basic"
  },
```

(The full document has 166 lines; every top-level key is described in
[API: the evaluation result](api.md#the-evaluation-result).) Here the `context` of the request is the
trusted context: the CLI trusts whatever the request file contains, which is why it is a tool for
authors and not an API.

`compare` is the tool for releasing a new catalog: it shows what a change does to one request. With a
copy of the catalog in which the memory domain ends at 4 GiB instead of 64 GiB:

```
$ python -m app.engine compare my-catalog my-catalog-v2 request.yml
{
  "from": {
    "id": "tiny",
    "version": "1",
    "hash": "130e16e387222880bdeddf57a6ec0be5c42e01d86011b6734679733992f00523",
    "schema_version": 3,
    "mode": "demo"
  },
  "to": {
    "id": "tiny",
    "version": "2",
    "hash": "5d25b8df7a4b375a45c1d484b33e281bb6fbf3b9bef10d11e296f393cd4d60ca",
    "schema_version": 3,
    "mode": "demo"
  },
  "differences": [
    {
      "path": "checks.field:ram:domain.code",
      "change": "changed",
      "before": "DOMAIN",
      "after": "OUTSIDE_DOMAIN"
    },
    {
      "path": "checks.field:ram:domain.outcome",
      "change": "changed",
      "before": "passed",
      "after": "failed"
    },
    {
      "path": "orderable",
      "change": "changed",
      "before": true,
      "after": false
    }
  ],
  "before": {
    "orderable": true,
    "completeness": "complete"
  },
  "after": {
    "orderable": false,
    "completeness": "complete"
  }
}
```

The comparison covers `orderable`, `completeness`, `variant`, every check's outcome and code, the order
items' quantities, the price totals and the derived values. The same comparison runs behind
`POST /catalog/check` as the *impact* on stored configurations ([API](api.md#catalog-releases)).

```
$ python -m app.engine operators | head -n 8
# Operator reference

Generated from the operator registry (`python -m app.engine operators`). An operator that is not listed here does not exist; using one is a catalog error.

## Logic

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
```

```
$ python -m app.engine schema schemas/v3
schemas/v3/expression.schema.json
schemas/v3/manifest.schema.json
schemas/v3/catalog-file.schema.json
```

The schemas are for editor completion and CI linting of the structure; the engine itself validates
with the same definitions, which is stricter (references, expressions, semantics).

## A first catalog

The smallest useful catalog: one product, two rules, a workflow, an export, tests. The three files are
the whole catalog.

`my-catalog/catalog.yml`

```yaml
schema_version: 3
catalog:
  id: tiny
  version: "1"
  mode: demo
requires: [core/1, expressions/1, units/1, products/1, rules/1, workflows/1, approvals/1, exports/1, tests/1]
files:
  - {path: model.yml, sections: [units, roles, events, operations, workflows, products, rules, exports]}
  - {path: tests.yml, sections: [tests]}
```

`my-catalog/model.yml`

```yaml
units:
  - {id: GiB, dimension: data, factor: 1073741824}
  - {id: TiB, dimension: data, factor: 1099511627776}

roles:
  - {id: requester, grants: {permissions: ["tiny:request"]}}
  - {id: reviewer, grants: {permissions: ["tiny:review"]}}

events:
  - {id: submitted}

operations:
  - {id: create, from_states: [none], to_state: ordered}

workflows:
  - id: simple
    initial: draft
    states:
      - {id: draft}
      - {id: review, editable: false}
    transitions:
      - id: submit
        from: [draft]
        to: review
        roles: [requester]
        requires: {evaluation: complete}
        record_events: [submitted]
        lock: [name]

products:
  - id: vm
    label: Virtual machine
    operations: [create]
    workflow: simple
    fields:
      - {id: name, type: string, required: true}
      - id: cpu
        type: integer
        required: true
        domain: {intervals: [{min: 1, max: 16}]}
      - id: ram
        type: quantity
        unit: GiB
        required: true
        domain: {intervals: [{min: 1, max: 64}]}
      - {id: tier, type: enum, values: [basic, premium], default: basic}

rules:
  - id: ram-per-cpu
    title: Memory per CPU
    use: std.ratio
    with:
      numerator: {magnitude: {value: $input.ram, unit: GiB}}
      denominator: $input.cpu
      min: 1
      max: 8
    when: {gt: [$input.cpu, 0]}
    paths: [input.ram, input.cpu]
  - id: premium-needs-ram
    assert: {implies: [{eq: [$input.tier, premium]}, {ge: [{magnitude: {value: $input.ram, unit: GiB}}, 8]}]}
    code: PREMIUM_NEEDS_RAM
    message: "The premium tier needs at least 8 GiB."
    paths: [input.tier, input.ram]

exports:
  - id: sizing
    format: csv
    columns:
      - {name: name, value: $input.name}
      - {name: cpu, value: $input.cpu}
      - {name: ram_gib, value: {magnitude: {value: $input.ram, unit: GiB}}}
```

`my-catalog/tests.yml`

```yaml
tests:
  - id: valid-vm
    description: A complete configuration is orderable and has nothing open.
    product: vm
    operation: create
    input: {name: web-1, cpu: 4, ram: 8 GiB}
    expect:
      orderable: true
      completeness: complete
      values: {tier: basic}
      outcomes: {ram-per-cpu: passed, premium-needs-ram: passed}

  - id: nothing-entered
    product: vm
    operation: create
    input: {}
    expect:
      orderable: false
      completeness: incomplete
      needs_input: [name, cpu, ram]

  # Boundary tests: one value below, on and above each edge of the domain.
  - id: cpu-below-lower-bound
    product: vm
    operation: create
    input: {name: web-1, cpu: 0, ram: 8 GiB}
    expect: {orderable: false, outcomes: {"field:cpu:domain": failed}, codes: {present: [OUTSIDE_DOMAIN]}}
  - id: cpu-on-lower-bound
    product: vm
    operation: create
    input: {name: web-1, cpu: 1, ram: 1 GiB}
    expect: {outcomes: {"field:cpu:domain": passed}}
  - id: cpu-on-upper-bound
    product: vm
    operation: create
    input: {name: web-1, cpu: 16, ram: 64 GiB}
    expect: {outcomes: {"field:cpu:domain": passed}}
  - id: cpu-above-upper-bound
    product: vm
    operation: create
    input: {name: web-1, cpu: 17, ram: 64 GiB}
    expect: {outcomes: {"field:cpu:domain": failed}, codes: {present: [OUTSIDE_DOMAIN]}}

  - id: units-are-converted
    description: 1 TiB is 1024 GiB, which is above the 64 GiB domain.
    product: vm
    operation: create
    input: {name: web-1, cpu: 16, ram: 1 TiB}
    expect: {outcomes: {"field:ram:domain": failed}}

  - id: premium-tier-needs-memory
    kind: choices
    field: tier
    product: vm
    operation: create
    input: {name: web-1, cpu: 4, ram: 4 GiB}
    expect:
      available: [basic]
      unavailable: {premium: [PREMIUM_NEEDS_RAM]}

  - id: duplicate-product-is-rejected
    kind: catalog
    patch:
      - {op: add, section: products, value: {id: vm, label: Copy}}
    expect: {valid: false, diagnostics: [DUPLICATE_ID]}

  - id: submit-needs-the-requester-role
    kind: workflow
    product: vm
    operation: create
    input: {name: web-1, cpu: 4, ram: 8 GiB}
    steps:
      - {transition: submit, roles: [reviewer], expect: {allowed: false, reasons: [ROLE_REQUIRED], state: draft}}
      - {transition: submit, roles: [requester], expect: {allowed: true, state: review}}
      - {input: {name: web-2}, expect: {locked: [name]}}

  - id: sizing-export
    kind: export
    export: sizing
    product: vm
    operation: create
    input: {name: web-1, cpu: 4, ram: 8 GiB}
    expect:
      equals: |
        name,cpu,ram_gib
        web-1,4,8
```

```
$ python -m app.engine check my-catalog --tests
catalog 'tiny' version 1 is valid (0 warning(s), hash 130e16e38722)
PASS  valid-vm
PASS  nothing-entered
PASS  cpu-below-lower-bound
PASS  cpu-on-lower-bound
PASS  cpu-on-upper-bound
PASS  cpu-above-upper-bound
PASS  units-are-converted
PASS  premium-tier-needs-memory
PASS  duplicate-product-is-rejected
PASS  submit-needs-the-requester-role
PASS  sizing-export

11/11 tests passed
```

`test` runs only the tests; `--id` (repeatable) picks tests by id:

```
$ python -m app.engine test my-catalog --id cpu-on-upper-bound --id cpu-above-upper-bound
PASS  cpu-on-upper-bound
PASS  cpu-above-upper-bound

2/2 tests passed
```

### A technical error fails a test

The rule `ram-per-cpu` carries `when: {gt: [$input.cpu, 0]}` because the ratio divides by `cpu`. Without
the line, `cpu: 0` does not make the rule *fail* — it makes the evaluation *error*
([Rule language](rule-language.md#technical-errors)), and any test that does not expect the error
fails:

```
$ python -m app.engine test my-catalog-noguard --id cpu-below-lower-bound
FAIL  cpu-below-lower-bound
      unexpected engine errors: DIVISION_BY_ZERO division by zero

0/1 tests passed
```

(`my-catalog-noguard` is `my-catalog` with that one line removed.) A test can expect the error
explicitly with `errors: [DIVISION_BY_ZERO]`.

## Test files

Tests are items of the `tests` section; register the file with `sections: [tests]` in the manifest.
Every kind has the keys below in addition to the common item keys (`id` is required; `label`,
`description`, `tags`, `provenance`, `attrs` are accepted).

| Key | Type | Used by | Meaning |
|---|---|---|---|
| `kind` | `evaluate` \| `choices` \| `catalog` \| `workflow` \| `export` | all | Default `evaluate`. |
| `product` | id | evaluate, choices, workflow, export | The product to configure. |
| `operation` | id | evaluate, choices, workflow, export | The operation. |
| `input` | mapping | evaluate, choices, workflow, export | The user's values, written the way a client sends them (`ram: 8 GiB`, `vcpu: {$state: unknown}`). |
| `existing` | mapping or `null` | evaluate, choices, workflow, export | The stored baseline for operations that compare (`$existing`). |
| `context` | mapping | all that evaluate | The **trusted context**: `evaluation_date`, `lifecycle_state`, `events`, `approvals`, `groups`, `shared_existing`, `evidence`, `actor`, and for exports `record`, `records`, `excluded_classifications`. The special key `confirmations` (a list of derivation ids) is taken out of the context and sent as the request's confirmations. |
| `field` | text | choices | The field whose choices are judged. |
| `patch` | list | catalog | Changes applied to a copy of the catalog (below). |
| `steps` | list | workflow | The scenario (below). |
| `state` | mapping | workflow | Initial workflow instance state, for example `{state: reserved, entered_at: 2026-06-01}` or `{state: active}` for a server that is already in operation. |
| `requester` | text | workflow | Identity of the requester, for the self-approval rule; default `requester`. |
| `export` | id | export | The export profile to render. |
| `expect` | mapping | all (for workflow: optional) | What must hold. A test without `expect` and without `steps` is `MISSING_KEY`. |

A test that raises an exception is a failing test (`test raised …`), never a crashing runner.

## Test kinds

### `evaluate` (default)

The request is `{product, operation, values: input, existing, confirmations, context}`; the result is
the same document the API returns ([API](api.md#the-evaluation-result)). Every `expect` key is optional;
the ones given must all hold.

| `expect` key | Value | Passes when |
|---|---|---|
| `orderable` | boolean | equals the result's `orderable` |
| `completeness` | `complete` \| `incomplete` \| `unresolved` \| `error` | equals `completeness` |
| `variant` | id or `null` | equals the selected variant |
| `outcomes` | mapping check id → outcome | each named check has that outcome. If no check has the id, the rule id is tried: for a `for_each` rule *all* per-element results together must have exactly that one outcome. A missing check fails with "no such check". |
| `codes` | `{present: [...], absent: [...]}` | every `present` code occurs on a check that is *not* `passed` / `not_applicable`; no `absent` code does |
| `needs_input` | list of paths | every path is among the result's missing inputs; `ram` and `input.ram` are the same, and `disks[1].tier` names a nested path. Further missing inputs are allowed. |
| `approvals` | mapping approval type → status | equals exactly the mapping of every approval the configuration needs (`none`, `granted`, `expired`, `stale`, `rejected`, `recheck`) |
| `derived` | mapping name → value | each derived value equals the given one |
| `values` | mapping name → value | each normalised value equals the given one (a quantity is written `{value: 8, unit: GiB}`) |
| `options` | list of option ids | the effective options equal the list (order does not matter) |
| `items` | mapping key → quantity, mapping or `null` | a number compares the item's `quantity`; a mapping must be a subset of the item (`{quantity: 4, unit: vcpu, status: new}`); `null` means the item must be absent |
| `items_exact` | boolean | with `true`, no other item exists than those named in `items` |
| `price` | `{completeness, price_list, lines, totals}` | `completeness` and `price_list` equal; every named line (price positions **and** adjustments, by id) matches — a number compares `amount`, a mapping must be a subset (`{amount: 0, status: included}`), `null` means absent; every named total equals `amount`, keyed by `charge` or `charge:period` (`"recurring:month"`) |
| `errors` | list of codes | the engine errors have exactly these codes. **Without this key any engine error fails the test** ("unexpected engine errors") |

Examples from the demo catalog ([`examples/tests/evaluation.yml`](../../examples/tests/evaluation.yml)) —
the exclusive end of a sales window and an event-relative price:

```yaml
  - id: first-day-after-phase-out-window
    description: The window end is exclusive. Only the variant is closed, the product window is still open.
    product: virtual-server
    operation: create
    context: {evaluation_date: 2027-07-01}
    input: {name: p-a, environment: "nimbus:dev", os_family: tux, service_class: bronze, vcpu: 2, ram: 8 GiB,
            disks: [{id: sys, tier: standard, size: 40, role: system}]}
    expect:
      orderable: false
      variant: vs-basic
      codes: {present: [OUTSIDE_WINDOW]}
      outcomes:
        "availability:variant:new_order:sales-bronze": failed
        "availability:product:new_order:sales-gen2": passed

  - id: event-relative-discount-applies
    description: A change two months after the confirmed provisioning still carries the introductory discount.
    product: virtual-server
    operation: change
    existing: {name: p-a, environment: "nimbus:dev", os_family: tux, vcpu: 4, ram: 16 GiB,
               disks: [{id: sys, tier: standard, size: 50, role: system}]}
    context:
      lifecycle_state: active
      evaluation_date: 2026-08-10
      events: {provisioning_completed: {at: 2026-06-15, confirmed: true}}
    input: {name: p-a, environment: "nimbus:dev", os_family: tux, vcpu: 4, ram: 16 GiB,
            disks: [{id: sys, tier: standard, size: 50, role: system}]}
    expect:
      price:
        completeness: complete
        lines:
          storage: {amount: 0, status: included}                   # 50 GiB are included
          introductory-discount: {amount: -9.8, base_amount: 98}   # 10 % of 50 + 48
        totals: {"recurring:month": 88.2}
```

The demo catalog's tests never use "today": every test that depends on a date passes a fixed
`context.evaluation_date` (most of them 2026-06-01, a Monday), so the 117 tests give the same result on
any day.

### `choices`

Judges every candidate value of one field with a trial evaluation and reports which are available and
why not ([API: choices](api.md#choices)). Needs `field`; the request is built like an `evaluate` test.

| `expect` key | Value | Passes when |
|---|---|---|
| `available` | list of choice ids | the ids of the available choices are exactly these. A choice that is only possible with an approval counts as available. |
| `unavailable` | mapping id → list of codes | each named choice is unavailable and its reasons contain each listed code |
| `approval_required` | list of ids | each named choice has `approval_required: true` |
| `truncated` | boolean | the candidate list was (not) too long to judge (`limits.max_choices`) |
| `domain` | mapping | the given mapping is a subset of the field's evaluated domain (`values`, `intervals`, `exceptions`, `unit`) — ranges stay ranges, they are never expanded |

```yaml
  - id: choices-keep-ranges-as-ranges
    kind: choices
    product: virtual-server
    operation: create
    field: ram
    context: {evaluation_date: 2026-06-01}
    input: {os_family: tux, vcpu: 4}
    expect:
      available: [8, 16, 32, 64]
      domain: {intervals: [{min: 2, max: 256, step: 2}], unit: GiB}
```

Candidates come from the field's `values` / `dimension`, a `ref` field's targets, `true`/`false` for a
boolean, a list field's item type, the product's options (`field: options`), or, for any other field,
its `presets` (else `domain.values`). A choice that needs an approval is available with
`approval_required: true`; verified with a field whose preset `128` lies in an exception of the domain
that names an approval type: `expect: {available: [8, 64, 128], approval_required: [128]}` passed.

Two rules decide what counts as a reason against a choice ([API: choices](api.md#choices)); the demo
catalog has a test for each in [`examples/tests/paths.yml`](../../examples/tests/paths.yml):

- A failing rule that declares `paths` makes a choice unavailable only when those paths name the judged
  field. `gold-stays-selectable-before-redundancy-is-chosen`: the rule `vs-gold-needs-redundancy` fails
  for Gold without redundancy, but its `paths` are `input.options` and `input.cluster`, so
  `field: service_class` reports `available: [bronze, silver, gold]`.
- For a multi-select field (`options`, a `list` or a `set`) a check that fails both with and without the
  candidate is not a reason against it. `missing-redundancy-does-not-grey-out-other-options`: with
  `service_class: gold` and nothing selected, the redundancy rule fails whichever option is added, and
  all six options stay available.

### `catalog`

Applies a patch to the catalog's *source* sections (before templates and inheritance are expanded),
re-validates the result, and says whether it is accepted. Tests of what the loader must catch.

| `patch` entry | Meaning |
|---|---|
| `{op: add, section, value}` | Append `value` to the section (its `id` is taken from the value). |
| `{op: replace, section, id, value}` | Replace the item `id` (appended if it does not exist). |
| `{op: remove, section, id}` | Remove the item `id` (nothing happens if it does not exist). |

| `expect` key | Value | Passes when |
|---|---|---|
| `valid` | boolean | the patched catalog is (not) accepted |
| `diagnostics` | list of codes | each code is among the *errors* of the rejected catalog |

```yaml
  - id: duplicate-product-id
    kind: catalog
    patch:
      - {op: add, section: products, value: {id: virtual-server, label: Copy}}
    expect: {valid: false, diagnostics: [DUPLICATE_ID]}

  - id: overlapping-rows-with-priority-are-fine
    kind: catalog
    patch:
      - op: add
        section: tables
        value:
          id: overlap
          on_overlap: priority
          keys: [{id: vcpu, match: range}]
          rows: [{vcpu: {min: 1, max: 8}, ram_max: 32, priority: 1}, {vcpu: {min: 8, max: 16}, ram_max: 64, priority: 2}]
    expect: {valid: true}
```

The patched catalog is loaded without its own tests and without `activation`, so a catalog test cannot
recurse into itself.

### `workflow`

Walks a configuration through its workflow: transitions, roles, evidence, events, approvals, locks,
expiries and deadlines. The scenario is a list of **steps**; a step is processed in this order:

1. `operation` — starts a new operation on the stored configuration: the request's operation becomes
   the given one, the values as evaluated in the previous step (defaults and bundle values included;
   in a first step: the test's `input`) become `existing`, and the workflow instance goes back to its
   `initial` state with no locks and no evidence. Events and approvals on file stay, and so does the
   lifecycle state: a transition into a state with a `lifecycle_state` sets `context.lifecycle_state`
   for the following steps, which is what lets a `change` start after `go-live`.
2. `input` — merged into the values. If fields locked by an earlier transition would change, the
   change is dropped and reported to `expect.locked`.
3. `evidence` — `{name: reference}` put on file.
4. `events` — event dates put on file.
5. The state is updated for expiries at the step's time `at`.
6. The configuration is evaluated (with the approvals granted so far and the events on file).
7. `approve` — records a decision; the step ends here.
8. otherwise, without `transition`: checks `expect.state`, `expect.offered`, `expect.orderable`,
   `expect.completeness` and `expect.deadlines`.
9. otherwise the transition is tried and applied if allowed. Only the transitions of the current
   operation exist ([Catalog format: workflows](catalog-format.md#workflows)); any other is
   `TRANSITION_NOT_AVAILABLE`.

| Step key | Meaning |
|---|---|
| `at` | The time of the step (`evaluation_date`); default: the test's `context.evaluation_date`. |
| `operation` | Operation id: start this operation on the configuration as it stands (a change or a decommissioning of a server that went live earlier in the same test, or of one the test starts with through `state: {state: active}`). |
| `input` | Values to merge into the configuration. |
| `evidence` | Evidence references to put on file. |
| `events` | `{event: {at, confirmed}}` or `{event: date}` put on file. |
| `transition` | Transition id to attempt. |
| `roles` | The catalog roles the acting identity holds for this transition. |
| `claimed` | `{revision, catalog_hash}`: what the actor looked at (the evaluation's `revision` fingerprint and the catalog hash); a mismatch is `STALE_REVISION` / `STALE_CATALOG`. |
| `approve` | `{type, actor, roles, evidence, decision}`: a decision (`granted` by default, `actor` defaults to `approver`). |
| `expect` | See below. |

| Step `expect` key | Meaning |
|---|---|
| `allowed` | whether the transition was allowed |
| `reasons` | codes that must appear among the reasons (for an approval: why it was refused; for a transition that does not exist in the current state or does not belong to the current operation: `TRANSITION_NOT_AVAILABLE`) |
| `state` | the state after the step |
| `offered` | (step without `transition`) exactly these transition ids are offered in the current state for the current operation and the step's `roles`, whether allowed or not; order does not matter, `[]` means none |
| `orderable`, `completeness` | (step without `transition`) equal the evaluation of the step |
| `locked` | exactly these field paths were changed by `input` although locked |
| `actions` | exactly these action types came out of the transition, in order (`[emit_event, export]`) |
| `granted` | whether the `approve` decision was recorded (it needs an open approval of that type and no reason against it) |
| `deadlines` | (step without `transition`) mapping deadline id → status (`not_started`, `running`, `paused`, `overdue`, `met`, `missed`, `unknown`); a subset of the deadline statuses |

A `workflow` test needs a product with a `workflow`. The test-level `expect` is optional; the steps carry
the expectations.

```yaml
  - id: approval-lifecycle
    kind: workflow
    description: An approval covers a defined configuration, expires and becomes stale when the covered fields change.
    product: virtual-server
    operation: create
    context: {evaluation_date: 2026-06-01, confirmations: [derive-ha-partner]}
    input: {name: p-a, environment: "nimbus:dev", os_family: tux, service_class: gold, vcpu: 32, ram: 384 GiB,
            options: [ha-pair], disks: [{id: sys, tier: standard, size: 40, role: system}]}
    steps:
      - {transition: submit, roles: [requester], expect: {allowed: true, state: review}}
      - {transition: reserve, roles: [reviewer], expect: {allowed: false, reasons: [NOT_ORDERABLE, APPROVAL_PENDING]}}
      # The wrong role cannot approve; the requester cannot approve their own request.
      - {approve: {type: oversize-approval, roles: [reviewer], actor: rita}, expect: {granted: false, reasons: [ROLE_REQUIRED]}}
      - {approve: {type: oversize-approval, roles: [capacity-manager], actor: requester}, expect: {granted: false, reasons: [SELF_APPROVAL]}}
      - {approve: {type: oversize-approval, roles: [capacity-manager], actor: carla}, expect: {granted: true}}
      - {transition: reserve, roles: [reviewer], expect: {allowed: true, state: reserved}}
      - {transition: reject, roles: [reviewer], expect: {state: draft}}
      # 31 days later the approval has expired.
      - {at: 2026-07-02, transition: submit, roles: [requester], expect: {state: review}}
      - {at: 2026-07-02, transition: reserve, roles: [reviewer], expect: {allowed: false, reasons: [APPROVAL_PENDING]}}
```

A test may walk through several operations. The step key `operation` starts the next one on the
configuration as it stands; from then on only that operation's transitions are offered. From
[`examples/tests/paths.yml`](../../examples/tests/paths.yml), a change of a server that the test starts
with in operation:

```yaml
  - id: virtual-server-change-is-checked
    kind: workflow
    description: A change is judged against the server in operation — disks cannot shrink, the OS stays.
    product: virtual-server
    operation: create
    context: {evaluation_date: 2026-06-01, lifecycle_state: active}
    state: {state: active}
    input: {name: p-web-01, environment: "nimbus:prod", os_family: tux, vcpu: 4, ram: 16 GiB,
            disks: [{id: sys, tier: standard, size: 50, role: system}, {id: data, tier: fast, size: 200}]}
    steps:
      - {operation: change, input: {os_family: pane}, expect: {state: draft, orderable: false}}
      - {input: {os_family: tux, disks: [{id: sys, tier: standard, size: 50, role: system}]}, expect: {orderable: false}}
      - {input: {disks: [{id: sys, tier: standard, size: 50, role: system}, {id: data, tier: fast, size: 400}]},
         expect: {orderable: true}}
      - {transition: submit, roles: [requester], expect: {allowed: true, state: review}}
      - {transition: apply-change, roles: [reviewer], expect: {allowed: true, state: active}}
```

and the steps of `virtual-server-life-cycle` in the same file that check which transitions each
operation is offered:

```yaml
      - {expect: {state: draft, orderable: true, offered: [submit, cancel]}}                  # new server
      - {at: 2026-09-01, operation: change, input: {ram: 32 GiB}, expect: {state: draft, orderable: true, offered: [submit]}}
      - {at: 2026-09-01, expect: {offered: [reject, apply-change]}}                           # after submit
      - {at: 2027-03-01, operation: decommission, expect: {state: draft, offered: [submit, withdraw]}}
      - {at: 2027-03-10, expect: {state: decommissioned, offered: [], deadlines: {data-deletion: running}}}
```

A failing expectation names the step, verified with a private file:
`step 1: offered transitions: expected ['submit'], got ['cancel', 'submit']` and
`step 1: orderable: expected False, got True`.

The reasons a transition can be refused with are `ROLE_REQUIRED`, `EVALUATION_REQUIRED`,
`STALE_REVISION`, `STALE_CATALOG`, `EVALUATION_ERROR`, `EVALUATION_INCOMPLETE`, `NOT_ORDERABLE`,
`APPROVAL_PENDING`, `EVIDENCE_REQUIRED`, `EVENT_REQUIRED`, `CONDITION_UNDETERMINED`,
`CONDITION_NOT_MET`, and `TRANSITION_NOT_AVAILABLE` (verified: `apply-change` attempted in `review`
during a `create`); for approvals `UNKNOWN_APPROVAL_TYPE`, `ROLE_REQUIRED`, `EVIDENCE_REQUIRED`,
`SELF_APPROVAL`.

### `export`

Renders an export profile for the configuration the request describes (or for `context.records`) and
compares the output.

| `expect` key | Value | Passes when |
|---|---|---|
| `equals` | text | the content equals the text (surrounding whitespace ignored) |
| `contains` | list of text | the content contains each text |
| `excludes` | list of text | the content contains none of the texts — the way to prove that classified values stay out |
| `data` | mapping or list | for `json` / `yaml`: the given structure is a subset of the parsed output (lists must have the same length) |
| `error` | code | rendering is expected to fail with this engine error (for example `UNKNOWN_EXPORT`); the test passes when it does |

```yaml
  - id: export-hides-confidential-fields
    kind: export
    export: configuration-document
    product: virtual-server
    operation: create
    context: {evaluation_date: 2026-06-01}
    input: {name: p-web-01, environment: "nimbus:prod", os_family: tux, vcpu: 4, ram: 16 GiB, cost_center: CC-4711,
            disks: [{id: sys, tier: standard, size: 40, role: system}]}
    expect:
      excludes: ["CC-4711"]
      data:
        server: p-web-01
        variant: vs-standard
        sizing: {vcpu: 4, memory_gib: 16, storage_gib: 40}
        cost_center: null
        fields: {memory: {value: 16, unit: GiB}, key_reference: null}
        orderable: true
```

Verified on the demo catalog with a private file: `expect: {contains: ["NB-CPU,vCPU,2"], excludes: ["NB-HA"]}`
passed for the `order-sheet` export; `expect: {error: UNKNOWN_EXPORT}` passed for an export id that does
not exist; a `catalog` test with `{op: remove, section: windows, id: sales-gen2}` and
`expect: {valid: false, diagnostics: [UNKNOWN_REFERENCE]}` passed; and `{op: replace, section: units,
id: GiB, value: {...}}` with `expect: {valid: true}` passed.

## How numbers are compared

Comparisons of expected and actual values use one rule (`testing._same`), so a test is not sensitive to
how a number happens to be written:

| Case | Rule |
|---|---|
| numbers | Compared as exact decimals after converting both sides to text: `12.5`, `"12.5"` and `12.50` are equal; `0.1 + 0.2` computed by the engine equals `0.3` |
| booleans | Equal only to a boolean of the same value: `true` is not `1` |
| mappings | Must have **the same keys** and equal values (so `derived: {storage_total: {value: 240, unit: GiB}}` needs both keys) |
| lists | Same length, elementwise equal |
| anything else | Equal as plain data, or as text |

Where a *subset* is enough — `items` and `price.lines` mappings, export `data`, choices `domain` — the
expected mapping may list fewer keys than the actual one, recursively, while lists still have to match in
length. Prices are rounded by the price list; write the expected amount as the rounded value
(`storage: 17.1`).

## Private test files

A catalog's tests ship with it. Tests about confidential details — real article numbers, a customer's
sizing — must not. Put them in a separate file anywhere and pass it:

```yaml
# private.yml — the same shape as a tests section, under a top-level `tests` key
tests:
  - id: private-premium-small
    description: Premium needs at least 8 GiB.
    product: vm
    operation: create
    input: {name: web-1, cpu: 2, ram: 4 GiB, tier: premium}
    expect:
      orderable: false
      codes: {present: [PREMIUM_NEEDS_RAM]}
  - id: private-wrong-expectation
    product: vm
    operation: create
    input: {name: web-1, cpu: 4, ram: 8 GiB}
    expect: {orderable: false}
```

```
$ python -m app.engine test my-catalog --file private.yml --id private-premium-small --id private-wrong-expectation
PASS  private-premium-small
FAIL  private-wrong-expectation
      orderable: expected false, got true

1/2 tests passed
```

`--file` may be repeated. The file is validated like the `tests` section (wrong keys are diagnostics, a
missing top-level `tests` list is `INVALID_TYPE`); it is *not* registered in the manifest and never becomes
part of the catalog or its content hash. A failure prints what was expected and what came out.

## Tests as an activation gate

With

```yaml
activation:
  run_tests: true
```

in the manifest, loading the catalog **also runs its YAML tests** and refuses it if any fails. This is
what makes "the catalog works" a precondition for "the catalog is live": at boot, on reload, when a stored
release is activated. The previously active catalog stays in force. Verified by changing the cpu
domain of the catalog above to `max: 8` and adding the key:

```python
from app.engine import load_catalog, CatalogError
try:
    load_catalog("my-catalog-gate")
except CatalogError as exc:
    for diagnostic in exc.diagnostics:
        print(diagnostic)
```

```
ERROR CATALOG_TEST_FAILED <catalog> (tests.cpu-on-upper-bound): test 'cpu-on-upper-bound': outcome of 'field:cpu:domain': expected "passed", got "failed (OUTSIDE_DOMAIN: cpu: 16 is not an allowed value.)"
```

(one diagnostic per failing test; `load_catalog(directory, run_tests=False)` loads the directory anyway.)

Where the gate applies, verified through the REST layer with the same files:

| Action | Result |
|---|---|
| `POST /catalog/check` | `200`, `valid: true`, and `tests` reports `10 / 11` with the failure — a dry run always runs the tests (`run_tests` in the body, default `true`) |
| `POST /catalog/releases` | `422`, "The catalog was not stored." — tests must pass (unless the body says `run_tests: false`, which stores it) |
| `POST /catalog/releases/{hash}/activate` of a release stored with `run_tests: false` | `422` with the diagnostic `CATALOG_TEST_FAILED`; the active catalog is unchanged |

The command line tool deliberately loads without the gate (`check` printed "valid" for the same
directory above): use `check --tests` or `test` there, so that a failing test is reported as a test
result with its failure text rather than as a single diagnostic.

## Writing a boundary test

Most wrong limits are off by one at an edge, so test **three** values at every edge: just below, on, and
just above. The three outcomes must differ in the expected way (`failed`, `passed`, `failed` for a closed
interval).

The recipe, for the field `cpu` with `domain: {intervals: [{min: 1, max: 16}]}`:

| Edge | Input | Expected |
|---|---|---|
| below the lower bound | `cpu: 0` | `outcomes: {"field:cpu:domain": failed}`, `codes: {present: [OUTSIDE_DOMAIN]}` |
| on the lower bound | `cpu: 1` | `outcomes: {"field:cpu:domain": passed}` |
| on the upper bound | `cpu: 16` | `outcomes: {"field:cpu:domain": passed}` |
| above the upper bound | `cpu: 17` | `outcomes: {"field:cpu:domain": failed}`, `codes: {present: [OUTSIDE_DOMAIN]}` |

(These are the four boundary tests of the catalog above.) Rules for good boundary tests:

- **Name the check, not just `orderable`.** Other limits can make a configuration not orderable;
  `outcomes: {"field:cpu:domain": …}` pins the edge you mean. Check ids are in
  [Rule language](rule-language.md#codes-of-the-evaluation).
- **Make everything else valid.** Choose the other values so that the only open question is the edge —
  note `ram: 1 GiB` with `cpu: 1` in the lower-bound test, chosen so that the memory-per-CPU rule holds.
- **Test the exclusive end.** For a [window](units-and-time.md#windows) test the last instant inside and
  the first instant outside: the demo catalog's `last-day-of-phase-out-window` (`2027-06-30`, orderable)
  and `first-day-after-phase-out-window` (`2027-07-01`, `OUTSIDE_WINDOW`); for price lists
  `last-day-of-old-price-list` (`2025-12-31`, `list-2025`) and `first-day-of-current-price-list`
  (`2026-01-01`, `list-2026`). An open-ended window gets a test far in the future
  (`open-ended-window-stays-open`, `2040-03-15`).
- **Test steps.** A domain with `step: 2` needs a value inside the interval but off the step
  (`memory-step`: 7 GiB with a step of 2 is `OUTSIDE_DOMAIN`), and discrete `values` need a value
  *between* allowed ones (`discrete-values-are-not-a-range`: 3 between 2 and 4).
- **Test units.** The same quantity in another unit (`ram: 1 TiB` above) must land on the same side of
  the edge as its converted value.
- **Test "no row".** A table lookup with no matching row must fail, never pass
  (`value-outside-every-table-row`).

## JSON output for CI

`--json` makes `check` and `test` machine-readable; the exit code is the verdict, the document the
detail. Verified:

```
$ python -m app.engine --json test my-catalog --file private.yml --id cpu-on-upper-bound --id private-wrong-expectation
{
  "ok": false,
  "total": 2,
  "passed": 1,
  "failed": 1,
  "results": [
    {
      "id": "cpu-on-upper-bound",
      "kind": "evaluate",
      "ok": true,
      "failures": [],
      "description": ""
    },
    {
      "id": "private-wrong-expectation",
      "kind": "evaluate",
      "ok": false,
      "failures": [
        "orderable: expected false, got true"
      ],
      "description": ""
    }
  ],
  "catalog": {
    "id": "tiny",
    "version": "1",
    "hash": "130e16e387222880bdeddf57a6ec0be5c42e01d86011b6734679733992f00523",
    "schema_version": 3,
    "mode": "demo"
  }
}
```

(exit code 1.) A catalog that does not load prints
`{"ok": false, "diagnostics": [{"code", "severity", "message", "file", "path", "line"}, ...]}` and exits 1:

```
$ python -m app.engine --json check nonexistent
{
  "ok": false,
  "diagnostics": [
    {
      "code": "DIRECTORY_MISSING",
      "severity": "error",
      "message": "catalog directory does not exist",
      "file": null,
      "path": "",
      "line": null
    }
  ]
}
```

`check --json` on a valid catalog prints `ok`, `catalog`, the warnings under `diagnostics` and, with
`--tests`, the test report under `tests` (`ok`, `total`, `passed`, `failed`, `results`, `catalog`).

A CI job needs two lines:

```
python -m app.engine check my-catalog --tests
python -m app.engine test my-catalog --file private.yml     # if you keep private tests
```

and fails the build on exit code 1. The same report is available from a running plugin through
`GET /catalog/tests` and `POST /catalog/check` ([API](api.md)).
