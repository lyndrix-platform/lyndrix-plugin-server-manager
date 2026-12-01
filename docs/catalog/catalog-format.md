# Catalog format

A catalog is a directory of YAML (or JSON) files plus one manifest, `catalog.yml`. The engine reads it
strictly, checks it, and either activates it as a whole or rejects it with every diagnostic it found.
There is no partially loaded catalog.

This page is the reference for the manifest and for every section. Expressions are described in
[Rule language](rule-language.md), units and dates in [Units and time](units-and-time.md), the YAML
tests in [Tests and tools](tests-and-tools.md). The complete synthetic demo catalog "Nimbus" in
[`examples/`](../../examples) is the source of most examples; every product, name and number in it is
invented.

## Contents

- [Reading rules](#reading-rules)
- [Manifest](#manifest)
- [Files, sections and ids](#files-sections-and-ids)
- [Sections](#sections): units, formats, calendars, sources, events, parameters, definitions, windows,
  dimensions, [fields](#fields), types, objects, tables, options, option_groups, products, templates,
  rules, derivations, operations, price_lists, forms, environments, statuses, views, roles,
  approval_types, workflows, exports, tests
- [Merge and precedence rules](#merge-and-precedence-rules)
- [Diagnostics](#diagnostics)

## Reading rules

| Rule | Detail |
|---|---|
| Strict YAML | Duplicate mapping keys, anchors, aliases and merge keys (`<<`) are errors. Files larger than 2 MiB, more than 200 000 nodes or nesting deeper than 48 are refused. A catalog has at most 200 files. |
| Numbers are decimals | A non-integer number is read as an exact decimal, never as a float. `0.1 + 0.2` is `0.3`. |
| Unknown keys are errors | Every object accepts exactly the keys listed below. Open places are `attrs`, the `data` of an object and the free-form values of `parameters`, `with`, `defaults`, `fixed` and similar mappings. A typo is therefore a diagnostic, not a silently ignored key. |
| Identifiers | `id` values (and every reference to one) match `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$`. An integer is accepted and handled as its text. |
| Text | A key described as *text* takes a string or a mapping `locale → string` (`{en: "Memory", de: "Speicher"}`). The reader picks the requested locale, then `en`, then the first entry. `{name}` placeholders are allowed where the key is a message ([Rule language](rule-language.md#messages)). |
| Common keys | Every item of every section accepts `id`, `label`, `description`, `tags` (list of identifiers), `provenance` and `attrs` (free mapping). They are not repeated in the tables below. |
| YAML 1.1 booleans | The YAML reader treats unquoted `on`, `off`, `yes`, `no` as booleans. In `values: [on, off]` the two values become `true` and `false`; a country code `no` becomes `false`. Quote such values: `["on", "off", "no"]`. |
| Dates | An unquoted `2031-01-01` is a date. A timestamp such as `2031-06-01T10:30:00Z` is converted to UTC; time zones do not exist inside the engine. |
| Strings that start with `$` | In an expression context a string starting with `$` is a reference. `$$` at the start is a literal `$`. |

## Manifest

The manifest is `catalog.yml` (`catalog.yaml` and `catalog.json` are accepted, in that order). It is the
only file the loader looks for; it registers every other file.

```yaml
schema_version: 3

catalog:
  id: nimbus-demo
  version: "2026.2"
  label: Nimbus demo catalog
  mode: demo

requires: [core/1, expressions/1, units/1, time/1, tables/1, types/1, products/1, options/1,
           rules/1, templates/1, derivations/1, operations/1, pricing/1, objects/1, forms/1,
           workflows/1, approvals/1, exports/1, tests/1, provenance/1]

files:
  - {path: base.yml, sections: [units, formats, calendars, events, windows, sources, parameters, roles, environments, statuses]}
  - {path: model.yml, sections: [dimensions, types, objects, tables, definitions, options, option_groups]}
  - {path: products/virtual-server.yml, sections: [products, rules]}
  - {path: tests/evaluation.yml, sections: [tests]}

limits:
  max_choices: 100
```

(Excerpt of [`examples/catalog.yml`](../../examples/catalog.yml); the file registers 13 files.)

| Key | Type | Required | Meaning |
|---|---|---|---|
| `schema_version` | integer | yes | Must be `3`. Any other value is `UNSUPPORTED_SCHEMA_VERSION`. |
| `catalog.id` | identifier | yes | Name of the catalog. |
| `catalog.version` | text or number | yes | Free version label, shown in results and stored with every configuration. |
| `catalog.mode` | `demo` \| `production` | yes | Informational; the engine behaves the same in both. |
| `catalog.label` | text | no | Display name. |
| `catalog.valid_from`, `catalog.valid_until` | date | no | Only checked for order (`INVALID_WINDOW` when `valid_from` is not before `valid_until`). The engine does not refuse evaluations outside the interval. |
| `requires` | list of text | no | Engine capabilities the catalog needs (below). An unknown capability is `UNSUPPORTED_CAPABILITY`, so an older engine refuses a catalog instead of half-understanding it. |
| `files` | list, at least 1 entry | yes | The files of the catalog (below). |
| `limits.max_steps` | integer ≥ 1000 | no | Step budget of one evaluation. Default 400 000. |
| `limits.max_seconds` | number ≥ 0 | no | Wall-clock budget of one evaluation. Default 3.0. |
| `limits.max_choices` | integer ≥ 1 | no | Largest candidate list the choices function will judge one by one. Default 200; a longer list is returned with `truncated: true` and no per-choice verdicts. |
| `activation.run_tests` | boolean | no | When `true`, loading the catalog also runs its YAML tests and refuses it if one fails ([Tests and tools](tests-and-tools.md#tests-as-an-activation-gate)). |
| `classifications` | mapping classification → list of catalog roles | no | Which catalog roles may read fields of a classification. A classification not listed here is readable by everyone with read access. See [field `classification`](#fields) and [API](api.md#classification). |

### Engine capabilities

`requires` may list any of these (`loader.ENGINE_CAPABILITIES`):

`core/1`, `expressions/1`, `units/1`, `time/1`, `tables/1`, `types/1`, `products/1`, `options/1`,
`rules/1`, `templates/1`, `derivations/1`, `operations/1`, `pricing/1`, `objects/1`, `forms/1`,
`workflows/1`, `approvals/1`, `exports/1`, `tests/1`, `provenance/1`.

The engine does not check that a catalog lists the capabilities it uses; listing is the catalog's
promise that it needs them.

### `files`

| Key | Type | Required | Meaning |
|---|---|---|---|
| `path` | text | yes | Path relative to the catalog directory. Absolute paths and any path containing `..` are `PATH_OUTSIDE_CATALOG`; a path that resolves outside the directory (for example through a symbolic link) is too. A `.json` file is read as JSON, any other suffix as YAML. |
| `sections` | list of text, at least 1 | yes | The sections this file may contain. |
| `required` | boolean | no | Default `true`. With `false` a missing file is only an `OPTIONAL_FILE_MISSING` notice. |

What the loader reports for a manifest that goes wrong (verified with `python -m app.engine check`):

```
ERROR PATH_OUTSIDE_CATALOG catalog.yml:8 (files[0]): '../outside.yml' leaves the catalog directory
ERROR FILE_MISSING catalog.yml:9 (files[1]): registered file 'missing.yml' does not exist
INFO OPTIONAL_FILE_MISSING catalog.yml:10 (files[2]): optional file 'optional.yml' does not exist
ERROR DUPLICATE_FILE catalog.yml:12 (files[4]): file 'model.yml' is registered twice
ERROR SECTION_NOT_REGISTERED tests.yml:4 (products): section 'products' is not registered for this file in the manifest
WARNING UNREGISTERED_FILE extra.yml: file is not registered in the manifest and was ignored
```

A manifest-level error (invalid manifest, unsupported schema version or capability) stops the load
before any other file is read. A catalog that fails to load keeps the previously active catalog in the
running plugin.

## Files, sections and ids

- **File names carry no meaning.** `products/virtual-server.yml` is only a path. What a file may contain
  is exactly the list of sections the manifest gives it; a section in an unregistered position is
  `SECTION_NOT_REGISTERED`, an unknown section name is `UNKNOWN_SECTION`.
- **A section may be spread over any number of files.** Every file lists the sections it holds; the
  items of one section are collected across all files.
- **Ids are global per section and never merged or overridden.** Defining `units: GiB` in two files is
  `DUPLICATE_ID`, whatever the file order. There is no "later file wins" and no partial redefinition;
  to change an item, change its one definition. (To derive a variation of a product, use
  [inheritance](#merge-and-precedence-rules).)
- Rule ids are global: a product's inline rule must not reuse the id of a global rule.
- The prefix `std.` is reserved for the engine's own templates ([Rule language](rule-language.md#standard-templates)).
  Using it for your own id is `RESERVED_ID`.
- A file that registers a section but has no entry for it is fine; an empty section (`units:` with
  nothing) is accepted.
- The `parameters` section also accepts a short form: `parameters: {max_disks: 6}` is read as
  `[{id: max_disks, value: 6}]`.

## Sections

Each table lists the keys of the section's items in addition to the [common keys](#reading-rules).
*Required* means the loader reports `MISSING_KEY` without it.

Keys that the engine and the REST layer never read are marked *descriptive*: they are accepted, stored
and returned to clients that look at the catalog, but they change no result.

### units

Declares the units a catalog may use. Conversion exists only between units of one `dimension`
([Units and time](units-and-time.md)).

| Key | Type | Required | Meaning |
|---|---|---|---|
| `dimension` | identifier | yes | Free name of the physical or logical dimension (`data`, `virtual-cpu`). |
| `factor` | number > 0 | no | Size of one unit in the dimension's base unit; default `1`. `GiB` with factor `1073741824` and `TiB` with `1099511627776` are both bytes-based. |

```yaml
units:
  - {id: GiB, dimension: data, factor: 1073741824}
  - {id: TiB, dimension: data, factor: 1099511627776}
  - {id: vcpu, dimension: virtual-cpu}       # never convertible to a physical core
  - {id: core, dimension: physical-core}
```

### formats

A named text pattern, used by a field's `format` and by `{matches_format: ...}`.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `pattern` | text, ≤ 200 characters | no | Regular expression the whole text must match (full match). Back-references, look-around and nested unbounded repetition such as `(a+)+$` are refused (`INVALID_PATTERN`). |
| `min_length`, `max_length` | integer ≥ 0 | no | Length bounds of the text. When a format is used through `matches_format` or a field, `max_length` defaults to 1000 if the format gives none. |

```yaml
formats:
  - {id: host-label, pattern: "[a-z][a-z0-9-]{1,30}[a-z0-9]", max_length: 32}
  - {id: cost-center, pattern: "CC-[0-9]{4}"}
```

### calendars

| Key | Type | Required | Meaning |
|---|---|---|---|
| `working_days` | list of `mon`..`sun`, at least 1 | no | Default Monday to Friday. |
| `holidays` | list of dates | no | Additional non-working dates. |

Calendars are used by `business_days` durations ([Units and time](units-and-time.md#calendars)).

### sources

Identifiers of the documents a statement comes from. They are never resolved, fetched or shown to
non-administrators; they only give [provenance](#provenance) something to point at.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `title`, `kind`, `note` | text | no | Free descriptive text. |

### events

Lifecycle events (`order_confirmed`, `provisioning_completed`). An event has only the common keys. Its
date comes from trusted context, never from user input ([Units and time](units-and-time.md#events)).
Events are referenced by window bounds, workflow deadlines, transition `record_events` and
`requires.events`, and by `{event_date: ...}`.

### parameters

A named, reusable constant with provenance. Referenced as `{param: name}`.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `value` | any | one of `value` / `candidates` | The value. |
| `candidates` | list of `{id, value, provenance}` | one of `value` / `candidates` | Contradicting statements of the same value. `id` and `value` are required. |
| `resolution` | `{choose, reason}` | no | Names the candidate to use and why (both required). |
| `unit` | unit id | no | When given, the value is a quantity in that unit (`value: 20` with `unit: GiB` is `20 GiB`). |

`value` and `candidates` are mutually exclusive (`AMBIGUOUS_DEFINITION` when both or neither are
given). Candidates are never resolved automatically:

```yaml
parameters:
  - id: max_disks_per_server
    value: 6
    provenance: {source: demo-handbook, locator: "chapter 4, table 2", status: verified}
  - id: max_ram_per_vcpu
    unit: GiB
    candidates:
      - {id: handbook, value: 16, provenance: {source: demo-handbook, original: "16 GiB per vCPU"}}
      - {id: memo, value: 12, provenance: {source: demo-memo, interpretation: "GB read as GiB"}}
    resolution: {choose: handbook, reason: "The memo was withdrawn; the handbook is the reviewed source."}
  - id: burst_credit_limit          # left open on purpose
    candidates:
      - {id: draft-a, value: 100}
      - {id: draft-b, value: 250}
```

| Situation | What `{param: ...}` returns |
|---|---|
| `value` given | The value (a quantity if `unit` is set). |
| several candidates and a `resolution` | The chosen candidate's value. A `choose` naming no candidate is `UNKNOWN_REFERENCE`. |
| one candidate, no `resolution` | That candidate's value. |
| several candidates, no `resolution` | An *ambiguous* value. Every check that needs it becomes `unresolved`. The loader reports the warning `UNRESOLVED_CONFLICT`. |
| `provenance.status` is `disputed` or `open` | An *unknown* value, with the warning `UNRESOLVED_BASIS`. |

Verified with the Nimbus rule `burst-credit-limit`, which reads `burst_credit_limit`: for a request
with `forecast_egress: 500 GB` the check is `unresolved` (code `BURST_LIMIT`), and so is the evaluation
(`completeness: unresolved`, `orderable: false`).

### definitions

A named expression, referenced as `{def: name}`.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `expr` | expression | yes | The expression. |

```yaml
definitions:
  - id: total_disk_capacity
    expr: {sum: {over: $input.disks, as: d, value: $d.size}}
```

A definition is evaluated with no local variables of the caller: it sees the root namespaces
(`$input`, `$context`, ...) but not a loop variable of the rule that uses it. Definitions that use each
other in a cycle are `DEFINITION_CYCLE`.

### windows

A period in which something is allowed, sold, priced or supported. See
[Units and time](units-and-time.md#windows) for the exact bound semantics.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `purpose` | `marketing` \| `new_order` \| `change` \| `support` \| `operation` \| `price` \| `service` \| `other` | yes | What the window is for. A product's or variant's `availability` entry and an operation's `purposes` are matched by this. |
| `from` | bound | no | Start; `null` or absent means no start. |
| `until` | bound | no | End; `null` or absent means open end. |
| `from_inclusive` | boolean | no | Default `true`. |
| `until_inclusive` | boolean | no | Default `false`: `until` is the first instant that is *outside* the window. |

A *bound* is `null`, a date or datetime, or `{event: <event id>, offset: {amount, unit, calendar}}` (the
offset is optional; `amount` and `unit` are required inside it). The common key `label` is shown to the
user: the message of a closed window names it next to the id
([Units and time](units-and-time.md#windows)).

```yaml
windows:
  - {id: sales-gen2, label: Generation 2 sales, purpose: new_order, from: 2025-01-01, until: null}   # open end
  - {id: sales-bronze, label: Bronze phase-out, purpose: new_order, from: 2025-01-01, until: 2027-07-01}   # until is exclusive
  - {id: prices-2025, purpose: price, from: 2025-01-01, until: 2026-01-01}
  - {id: prices-2026, purpose: price, from: 2026-01-01, until: null}             # follows without a gap
  - id: introductory-period                                                      # relative to an event
    purpose: price
    from: {event: provisioning_completed}
    until: {event: provisioning_completed, offset: {amount: 3, unit: calendar_months}}
```

Two fixed bounds with `from` after `until` are `INVALID_WINDOW`.

The windows of the demo catalog's current products are open-ended, so the catalog can be ordered from on
any day; `sales-bronze` is the one that runs out (new orders up to and including 30 June 2027) and is
attached to the variant `vs-basic` only.

### dimensions

A named list of allowed values with display information; an `enum` field draws its values from it.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `values` | list of `{id, label, description, icon, color, attrs}`, at least 1 | yes | `id` is required. A value listed twice is `DUPLICATE_VALUE`. |

```yaml
dimensions:
  - id: service-class
    label: Service class
    values:
      - {id: bronze, label: Bronze, icon: looks_3,
         description: "Best effort, business hours. No services included; no HA pair, no Reef."}
      - {id: silver, label: Silver, icon: looks_two,
         description: "Extended hours, availability target. Includes monitoring."}
```

### Fields

Fields are not a section; they appear in `products.fields`, `types.fields` and inside other fields
(`fields`, `items`). A field is the unit of user input.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `id` | identifier | yes in products/types, no for an `items` field | The field name; it is the key in the input document. |
| `type` | see below | yes | The value type. |
| `label`, `help` | text | no | Display texts. |
| `required` | boolean or expression | no | Default `false`. An expression is evaluated with `$value` bound to the field's value; it may use `$input`. A missing required value is `needs_input`, not `failed`. |
| `default` | any | no | Value used when the key is absent from the input. Mutually exclusive with `default_expr`. |
| `default_expr` | expression | no | Like `default`, computed from the other values. Applied after the variant is known. |
| `visible` | boolean or expression | no | Default `true`. `$value` is available. Reported in `field_states`; a hidden field is still validated unless `when_hidden` says otherwise. |
| `editable` | boolean or expression | no | Default `true`. Informational for clients (`field_states`); the engine does not reject a value for a non-editable field. |
| `when_hidden` | `keep` \| `clear` \| `reject` | no | What happens to a value that is present while the field is hidden. `keep` (default) leaves it; `clear` replaces it with *not applicable* and records a change; `reject` is a failed check `FIELD_NOT_AVAILABLE`. |
| `classification` | identifier | no | Business classification (`public`, `internal`, `confidential`, any name). Mapped to roles in the manifest's `classifications`. |
| `format` | format id | no | For `string` and `identifier`: the text must match the format. |
| `min_length`, `max_length` | integer ≥ 0 | no | Text length bounds. `max_length` defaults to 4000. |
| `unit` | unit id | for `quantity` | The canonical unit. |
| `domain` | domain (below) | no | The allowed values. |
| `values` | list of scalars or `{id, label, description, icon, color}` | for `enum` unless `dimension` is given | The choices. |
| `dimension` | dimension id | for `enum` unless `values` is given | Take the choices from a dimension. |
| `source` | see below | for `ref` | Where the selectable targets come from. |
| `object` | type id | for `object` unless `fields` is given | The object type. |
| `fields` | list of fields | for `object` unless `object` is given | An inline object type. |
| `items` | field | for `list` / `set` | The entry type. |
| `min_items`, `max_items` | integer ≥ 0 | no | Entry count bounds for `list` / `set`. Fewer than `min_items` is `needs_input` (`TOO_FEW_ITEMS`); more than `max_items` is `failed` (`TOO_MANY_ITEMS`). No list may exceed 2000 entries. |
| `unique_by` | text | no | For a list of objects: the key whose values must be distinct (`DUPLICATE_ENTRY`). |
| `expr` | expression | for `computed` | The computation. |
| `checks` | list of field checks (below) | no | Field-level rules. |
| `export` | `{include, name}` | no | `include: false` keeps the value out of every export; `name` is the key under which the value appears in `$exported` ([Exports](#exports)). |
| `widget` | see [Forms](#forms) | no | Default widget. |
| `presets` | list of scalars | no | Suggested values shown next to a free input. With no enum or ref, they are also the candidates the choices function judges. |
| `placeholder`, `icon` | text | no | Display hints. |
| `bind` | `name`, `hostname`, `environment_id`, `server_type`, `status`, `notes`, `tags`, `os_type`, `os_family_id`, `os_version_id`, `service_class_id` | no | The inventory record column that receives this value when the configuration is saved ([API](api.md#saving-a-configuration)). A `status` is only applied if it is one of the catalog's `statuses`. |
| `group_key` | boolean | no | The value names a group. Configurations with the same value on this field are group members; rules reach the others with `{members: ...}`. |
| `provenance` | provenance | no | [Origin of the statement](#provenance). |

Which keys a type needs (`MISSING_KEY` otherwise): `computed` needs `expr`; `list` and `set` need
`items`; `ref` needs `source`; `enum` needs `values` or `dimension`; `quantity` needs `unit`; `object`
needs `object` or `fields`. `default` and `default_expr` together are `AMBIGUOUS_DEFINITION`.

#### Field types

| Type | Accepted input | Stored and returned as | Rejections |
|---|---|---|---|
| `string` | text | text | not text; `format`, `min_length`, `max_length` violated (`FIELD_FORMAT`) |
| `identifier` | text matching the id pattern, or the given `format` | text | `FIELD_FORMAT` |
| `boolean` | `true` / `false` | boolean | anything else (`FIELD_TYPE`) |
| `integer` | a whole number (`4`, `4.0`) | integer | text, `4.5`, booleans |
| `decimal` | a number or numeric text (`"2.675"`) | exact decimal; a non-integral value is a **string** in JSON results (`"0.1"`) | not a number |
| `quantity` | `"16 GiB"`, `{value: 16, unit: GiB}` or a bare number (taken in the field's `unit`) | `{value, unit}`, **in the unit the user used** | undeclared unit (`UNKNOWN_UNIT`), a unit of another dimension (`UNIT_MISMATCH`) |
| `date` | ISO date or datetime text, or a YAML date | `YYYY-MM-DD` (a datetime is cut to its date) | not a date |
| `datetime` | ISO date or datetime text | ISO datetime in UTC, no zone | not a date |
| `duration` | `{amount, unit, calendar?}` with a [duration unit](units-and-time.md#duration-units) | `{amount, unit[, calendar]}` | other keys, unknown unit |
| `enum` | one of the `values` / `dimension` ids, **of the same YAML type** (`2` is not `"2"`) | the id | `NOT_A_CHOICE` |
| `ref` | an id | the id | a mapping, list or boolean; an id that is not among the selectable targets (`INVALID_REFERENCE`) |
| `object` | a mapping of the declared fields | mapping | undeclared keys (`UNDECLARED_FIELD`), not a mapping |
| `list` | a list of `items` values | list | not a list; too many entries |
| `set` | like `list`, entries must be distinct | list | `DUPLICATE_ENTRY` |
| `computed` | **never taken from input** | the result of `expr`, recomputed on every evaluation | — |

Undeclared keys in the input are never stored silently; each is a failed check `UNDECLARED_FIELD`.
Computed fields that depend on each other in a cycle are `COMPUTATION_CYCLE`.

Verified with a catalog of one product that declares one field of every type, evaluated with
`ram: 512 MiB` (a unit the catalog does not declare):

```json
{
  "id": "field:ram:unknown_unit",
  "outcome": "failed",
  "code": "UNKNOWN_UNIT",
  "message": "'ram': unit 'MiB' is not declared in the catalog."
}
```

and, in the same product, `weight: 0.1` came back as `"0.1"`, `retention: {amount: 3, unit:
calendar_months}` unchanged, a `list` of `object` fields with `size: 40 GiB` and
`size: {value: 1, unit: TiB}` as `{"value": 40, "unit": "GiB"}` and `{"value": 1, "unit": "TiB"}`
(the original unit is kept), and a `computed` field `total` summing both disks as
`{"value": 1064, "unit": "GiB"}` (the first operand's unit).

#### `ref` fields

`source` is one of:

| Form | Meaning |
|---|---|
| `{section: <section>, where: <expression>, type: <type id>}` | The ids of the items of a catalog section. `type` keeps only items of that `type` (for `objects`). `where` is an expression with `$candidate` bound to the item (for `objects`, the object's `data` merged with `id`, `type`, `label`); a candidate for which `where` cannot be decided is selectable but marked undetermined. |
| `{path: <field path>, key: <key>}` | The entries of a list **inside the same configuration** (`path: disks` reads `$input.disks`); the id of an entry is its `key` (default `id`), its label the entry's `label` or the key. |

```yaml
- id: environment
  type: ref
  required: true
  source: {section: environments}
- id: boot_disk
  type: ref
  source: {path: disks, key: id}
  help: Must name one of the disks above.
```

A value that is not among the targets is the failed check `INVALID_REFERENCE`; a target whose
availability depends on missing input is `needs_input` (`REFERENCE_UNDETERMINED`).

#### `domain`

A domain states which values are allowed. A field with a `domain` is checked on every evaluation
(check id `field:<name>:domain`).

| Key | Type | Meaning |
|---|---|---|
| `values` | list of scalars | Discrete allowed values. **Never widened to a range**: `values: [1, 2, 4, 8, 16, 32]` does not allow 3. |
| `intervals` | list of intervals | Allowed ranges. |
| `exceptions` | list of `{id, when, values, intervals, approval, message}` | Conditional extra ranges. `id` is required. |

An interval has `min`, `max` (expressions; bounds may depend on other values; a bound that is written but evaluates to `null` is unavailable, not open), `min_inclusive`,
`max_inclusive` (default `true`; a missing bound is open), `step` (> 0) and `step_base` (the number
counting starts from; default: `min`, or 0). A `step` needs a constant `min` or a `step_base`
(`INVALID_INTERVAL`). A value is allowed if it is in `values` or in any interval; a quantity is
compared in the field's `unit` after conversion.

An *exception* applies only when its `when` is true. A value inside an applicable exception is
`requires_approval` when the exception names an `approval` type (code `DOMAIN_EXCEPTION`), otherwise
passed. It opens nothing else: another combination stays outside the domain. If a `when` cannot be
decided, the verdict is `needs_input`.

Verified with this field (and an integer field `cpu` next to it):

```yaml
- id: ram
  type: quantity
  unit: GiB
  domain:
    intervals: [{min: 2, max: 256, step: 2}]
    exceptions:
      - id: large
        when: {ge: [$input.cpu, 8]}
        intervals: [{min: 258, max: 512, step: 2}]
        approval: big-ram
        message: "{input.ram} needs an approval."
```

| Input | Check `field:ram:domain` |
|---|---|
| `cpu: 4, ram: 6` | `passed` (`DOMAIN`) |
| `cpu: 4, ram: 7` | `failed` (`OUTSIDE_DOMAIN`, "ram: 7 GiB is not an allowed value.") — off the step of 2 |
| `cpu: 4, ram: 1 TiB` | `failed` — 1024 GiB is above 256 |
| `cpu: 8, ram: 300` | `requires_approval` (`DOMAIN_EXCEPTION`, "300 GiB needs an approval.", severity `warning`, effect `block`) |
| `cpu: 4, ram: 300` | `failed` — the exception does not apply |
| `ram: 300` (no `cpu`) | `needs_input` ("The allowed range of ram needs: input.cpu.") |

and an interval with `min: 0, max: 10, min_inclusive: false, max_inclusive: false` rejects `0` and
`10` and accepts `5`.

#### `visible`, `required` and `when_hidden`

Verified with:

```yaml
- {id: encrypted, type: boolean, default: false}
- id: key_ref
  type: string
  visible: {eq: [$input.encrypted, true]}
  required: {eq: [$input.encrypted, true]}
  when_hidden: clear
- {id: retired, type: string, visible: false, when_hidden: reject}
```

| Input | Result |
|---|---|
| `{}` | `encrypted` is defaulted (`defaults_applied: [encrypted]`); `key_ref` is `visible: false`, `required: false` |
| `encrypted: true` | `key_ref` is `required: true`; check `field:key_ref:required` is `needs_input` ("... is required.") |
| `encrypted: false, key_ref: "k1"` | the value is replaced by `{"$state": "not_applicable"}`, `derived.changes` records `{kind: cleared, path: input.key_ref}`, `field_states.key_ref.cleared` is `true` |
| `retired: "x"` | failed check `field:retired:hidden`, code `FIELD_NOT_AVAILABLE` |

#### Field checks

`checks` attach rules to one field. A check is skipped while the field has no value.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `assert` | expression | yes | `$value` is the field's value. |
| `id` | identifier | no | Part of the check id `field:<path>:<id>`; the list index is used otherwise. |
| `when` | expression | no | The check applies only when this is true. |
| `message`, `code` | text | no | Message and code of the failure. |
| `kind` | `limit` \| `recommendation` \| `exception` | no | Preset for the outcome (see [Rule language](rule-language.md#outcome-severity-and-effect)). |
| `on_fail` | `{outcome, severity, effect, approval}` | no | Explicit outcome, severity, effect. A check whose outcome is `requires_approval` — through `kind: exception` or `on_fail.outcome` — must name `on_fail.approval` (`MISSING_KEY` otherwise). |

#### Provenance

Any item and any field may carry a `provenance`. It records where a statement comes from.

| Key | Type | Meaning |
|---|---|---|
| `source` | source id | Reference to a `sources` item (never fetched). |
| `locator` | text | Position inside the source. |
| `original` | any | The statement as found. |
| `normalized` | any | The value as the catalog uses it. |
| `interpretation` | text | Interpretation or conversion applied. |
| `status` | `draft` \| `verified` \| `disputed` \| `open` | Review status. |
| `checked_by_role` | text | Role that reviewed it. |
| `checked_at` | date | Review date. |
| `open_question` | text | What is unclear. |
| `supersedes`, `conflicts_with` | list of text | Ids of statements this replaces or contradicts. |

Only `source` (must exist) and `status` change behaviour: a `disputed` or `open` status on a
**parameter** or a **rule** makes every check that depends on it `unresolved` (and the loader emits the
warning `UNRESOLVED_BASIS`). On any other item the provenance is documentation.

### types

A named object type, used by `object` fields (`object: disk`) and by the `objects` section.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `fields` | list of fields | yes | The fields of the type. Duplicate field ids are `DUPLICATE_ID`. A type that an object uses must not declare `id`, `type` or `label`: they are the object's own keys (`RESERVED_KEY`). |

```yaml
types:
  - id: storage-tier
    label: Storage tier
    fields:
      - {id: replication, type: enum, values: [none, mirrored, triple], required: true}
      - {id: encryption_at_rest, type: boolean, required: true}
      - {id: iops_limit, type: integer, label: Technical limit (IOPS)}       # a limit ...
      - {id: iops_committed, type: integer, label: Committed minimum (IOPS)}  # ... is not a commitment
```

### objects

Typed data records for service properties (service levels, storage tiers, backup policies): facts that
belong to a product but are not input.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `type` | type id | yes | The object's type. |
| `data` | mapping | no | The values. Keys must be declared by the type (`UNDECLARED_FIELD`); a field with `required: true` must be present (`MISSING_KEY`). The loader checks the *keys* only, not the value types. |

```yaml
objects:
  - {id: standard, type: storage-tier, label: Standard,
     data: {replication: mirrored, encryption_at_rest: true, protocols: [block, file], iops_limit: 5000, iops_committed: 500}}
```

Use: a product assigns objects by role, and the result carries them under `objects` as
`{id, type, label, ...data}`. An entry is an object id (always assigned) or `{id, when}` (assigned only
while the condition holds; see [products](#products)):

```yaml
objects:
  service_level:
    - {id: sl-bronze, when: {eq: [$input.service_class, bronze]}}
    - {id: sl-silver, when: {eq: [$input.service_class, silver]}}
    - {id: sl-gold, when: {eq: [$input.service_class, gold]}}
```

Verified with the Nimbus virtual server: `objects.service_level` holds exactly one object, the level of
the chosen class — `sl-silver` for the default class, `sl-bronze` for `service_class: bronze`, `sl-gold`
for `gold`. An expression reads an object with
`{lookup: {section: objects, id: $disk.tier, field: protocols}}` (`id`, `type` and `label` always show the object's own values); a `ref` field selects among them with
`source: {section: objects, type: storage-tier}`.

### tables

A decision table. Rows are matched against the values of the *keys*.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `keys` | list of `{id, match}`, at least 1 | yes | The columns a lookup matches on. `match` is required and says what kind of cell the key holds: `exact` a plain value, `range` a `{min, max}` mapping, `set` a list. A plain value or `"*"` fits every kind; a row whose cell has another shape (a range under `exact`, a list under `range`) is `INVALID_VALUE`. |
| `rows` | list of mappings | yes | Each row has a value for **every** key, and any other columns (the result fields). At most 1500 rows (`TABLE_TOO_LARGE`) — use ranges, not one row per value. |
| `on_overlap` | `reject` \| `priority` | no | Default `reject`. |

A cell is one of: a plain value (equality); `"*"` (matches anything); a list (membership); a mapping
`{min, max, min_inclusive, max_inclusive}` (a range; bounds default to inclusive and an absent bound is
open).

Rows that can match the same key combination are `AMBIGUOUS_TABLE` under `reject`. Under `priority`,
overlapping rows are accepted if their numeric `priority` values differ; at lookup the highest priority
wins. Verified:

```yaml
tables:
  - id: t
    on_overlap: priority
    keys: [{id: k, match: range}]
    rows:
      - {k: {min: 1, max: 5}, v: low, priority: 1}
      - {k: {min: 7, max: 8}, v: high, priority: 1}
      - {k: "*", v: any, priority: 0}
```

`{table_lookup: {table: t, keys: {k: $input.k}, field: v}}` gave `low` for 3 and 5, `high` for 7 and
`any` for 9 (the wildcard row has the lowest priority). With `keys: [{id: size, match: exact}]` and a row
`{size: {min: 1}}` the loader answers `INVALID_VALUE … key 'size' is declared `match: exact` but the row
holds a range`. A lookup that finds no row returns *null*; a
lookup with fewer keys than the table has that matches several rows without a deciding priority is an
*ambiguous* value (`unresolved` for a check that needs it). Details in
[Rule language](rule-language.md#binders-definitions-parameters-tables).

### options

Add-on choices a product may offer, with relations between them.

| Key | Type | Meaning |
|---|---|---|
| `requires` | list of option ids | Must also be present. Violation: `OPTION_REQUIRES`, with a suggestion to add it. |
| `excludes` | list of option ids | Must not be present: `OPTION_EXCLUDES`. |
| `coupled_with` | list of option ids | Selected together or not at all: `OPTION_COUPLED`. |
| `replaces` | list of option ids | Compared with the stored configuration: when the existing configuration has the replaced option and this one is new, a change `option_replaced` is recorded; if both remain selected, `OPTION_REPLACES` fails. |
| `available` | expression | When false the option cannot be chosen (`OPTION_UNAVAILABLE`); when undecidable, `needs_input`. Evaluated with the root namespaces only. |
| `external_refs` | mapping text → text | *Descriptive.* |

An option that requires and excludes the same id, or requires itself or (through a chain of
`requires`) something it excludes, is `CONTRADICTION`.

### option_groups

| Key | Type | Required | Meaning |
|---|---|---|---|
| `options` | list of option ids, at least 1 | yes | Members. |
| `select` | `exactly_one` \| `at_least_one` \| `at_most_one` \| `any` | yes | How many members must be present. `exactly_one` / `at_least_one` with none selected is `needs_input` (`OPTION_GROUP_REQUIRED`); `exactly_one` / `at_most_one` with several is `failed` (`OPTION_GROUP_EXCLUSIVE`); `any` constrains nothing. |

### products

A product is what a user configures.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `abstract` | boolean | no | A base definition: it cannot be configured (`PRODUCT_NOT_ORDERABLE`) and is not listed to clients. Not inherited. |
| `extends` | product id | no | Inherit from another product ([merge rule](#merge-and-precedence-rules)). A cycle is `INHERITANCE_CYCLE`. |
| `fields` | list of fields | no | The input fields. A field declared twice is `DUPLICATE_ID`. |
| `options` | `{groups, included, optional, excluded}` | no | Which options are offered (below). |
| `compatibility` | list of `{id, allow, deny, message}` | no | Allowed or forbidden combinations (below). |
| `variants` | list of variants (below) | no | Orderable variants. |
| `variant_selection` | `unique` \| `priority` | no | Default `unique`. |
| `availability` | list of `{purpose, window}` | no | When the product is available for which purpose. |
| `rules` | list of rules | no | Inline rules, applied to this product only ([Rule language](rule-language.md#rule-anatomy)). |
| `operations` | list of operation ids | no | The operations offered for this product; absent or empty means every operation of the catalog. |
| `objects` | mapping role → list of object ids or `{id, when}` | no | Objects the result carries under `objects.<role>` (below). |
| `workflow` | workflow id | no | The order process of this product. |
| `form` | form id | no | The form that lays this product out. |
| `ui` | `{icon, color, order}` | no | Display hints for the product tile. |
| `composition` | `free` \| `bundle` | no | *Descriptive.* |
| `external_refs` | mapping text → text | no | *Descriptive.* Article numbers and the like; never used as ids. |

**Options of a product.** `options.included` are always part of the configuration; `optional` and the
members of `groups` may be chosen; `excluded` are removed from the offered set. An option both offered
(`included` or `optional`) and `excluded` is `CONTRADICTION`. The user's choice travels in the reserved
input key `options` (a list of option ids; it is not declared as a field). In expressions,
`$input.options` is the **effective** list (included + chosen + added by derivations − removed); the
result's `values.options` is only the user's selection, and `derived.options` shows `selected`,
`effective`, `added` and `removed`.

Verified with the Nimbus virtual server. It includes nothing for every class (no `options.included`):
`optional: [monitoring, patch-service, ha-pair, hardening]`, group `backup` with `at_most_one`. What a
service class includes is added by derivations (`derive-class-monitoring`, `derive-gold-patching`,
`derive-gold-backup`) and therefore shows up under `derived.options.added`:

| `values.options` | Outcome |
|---|---|
| `[]` (default class Silver) | effective `[monitoring]` (added by `derive-class-monitoring`), orderable |
| `[]` with `service_class: bronze` | effective `[]`, orderable — Bronze includes nothing |
| `[backup-basic, backup-extended]` | failed `OPTION_EXCLUDES` (twice, one per option: "Basic backup cannot be combined with 'Extended backup'.") and `OPTION_GROUP_EXCLUSIVE` |
| `[ha-pair]` with `service_class: bronze` | failed `OPTION_UNAVAILABLE` (the option's `available` condition excludes Bronze and members of an application cluster) and `needs_input` `CONFIRMATION_REQUIRED` |
| `[hardening]` | failed `OPTION_COUPLED` ("Security hardening can only be selected together with 'Managed patching'."), with the suggestion `{add: patch-service, message: "Add 'Managed patching'."}` |
| `[backup-extended]` with `service_class: bronze` | failed `OPTION_REQUIRES` ("Extended backup requires the option 'Monitoring'.") |
| `[nope]` | failed `UNKNOWN_OPTION` |
| `[]` with `service_class: gold` | effective `[monitoring, backup-basic, patch-service]`, all three added by derivations; failed `REDUNDANCY_REQUIRED` from the rule `vs-gold-needs-redundancy` (Gold needs the HA pair or an application cluster) |
| `[ha-pair]` with `service_class: gold` | effective `[ha-pair, monitoring, backup-basic, patch-service]`; the redundancy rule passes; `needs_input` `CONFIRMATION_REQUIRED` until `derive-ha-partner` is confirmed |

The messages and suggestions of `OPTION_REQUIRES`, `OPTION_EXCLUDES`, `OPTION_COUPLED` and
`OPTION_REPLACES` name the other option by its `label` (the id when it has none); the suggestion's
`add` / `remove` key carries the id.

**Objects of a product.** Each role lists object ids. A plain id is always assigned; an entry
`{id, when}` is assigned only while `when` (an expression over the root namespaces) is true. A condition
that cannot be decided yet (missing input) keeps the object; a condition that raises an engine error
drops the entry and is reported under `errors` (`source: objects:<role>:<id>`). An example is in
[objects](#objects).

**Compatibility.** Each row has exactly one of `allow` and `deny` (`AMBIGUOUS_DEFINITION` otherwise), a
mapping field → list of values. A `deny` row that matches (every listed field has one of the values) is
the failed check `compatibility:<id>` (`INCOMPATIBLE_COMBINATION`). If the product has `allow` rows, at
least one must match fully; if none matches but some are undecided because of missing input, the check
is `needs_input` (`COMPATIBILITY_UNDETERMINED`), else failed. Fields must be declared
(`UNKNOWN_REFERENCE`).

```yaml
compatibility:
  - {id: reef-needs-monitoring, deny: {os_family: [reef], service_class: [bronze]},
     message: "Reef Container OS needs platform monitoring and is offered from Silver upwards."}
```

**Variants.**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `match` | mapping field → scalar or list | yes | The field values that select this variant. A list means "any of". Fields must be declared. |
| `priority` | integer | no | Tie-breaker with `variant_selection: priority`. |
| `defaults` | mapping field → value | no | Values used when the user gave none. They replace a generic field `default` (see [precedence](#merge-and-precedence-rules)). |
| `fixed` | mapping field → value | no | Values a fixed bundle prescribes. |
| `availability` | list of `{purpose, window}` | no | Like the product's, for this variant. |
| `external_refs` | mapping text → text | no | *Descriptive.* |

Selection: a variant is *definite* when every `match` field has a value in the variant's list, *possible*
when a needed field is still empty and nothing contradicts it. One definite variant and no possible one
selects it (check `variant`, `passed`). Several definite variants are the `unresolved` check `AMBIGUOUS_VARIANT` unless
`variant_selection: priority` and the top priority is unique; the loader rejects variants that can match
the same selection (`AMBIGUOUS_VARIANTS`) unless priorities differ. With a possible variant left the
check is `needs_input` (`VARIANT_UNDETERMINED`); with none, failed `NO_MATCHING_VARIANT`.

`fixed` values are filled in when the user gave none (also when only a field `default` filled the
value); a **given** value that differs is the failed check `variant:<id>:fixed:<field>`
(`BUNDLE_FIXED_VALUE`).

Verified with the Nimbus `atlas-server` (fixed bundles, `variant_selection: priority`):

| Input (besides name and environment) | Result |
|---|---|
| `platform` missing | `variant` is `needs_input` (`VARIANT_UNDETERMINED`, "The variant depends on: platform.") |
| `platform: atlas-1` | variant `atlas-1-compute`; `sockets: 2`, `cores_per_socket: 24` filled from `fixed`, `dimm_size: 32`, `dimm_count: 8` from `defaults`; orderable |
| `platform: atlas-1, sockets: 1` | failed `variant:atlas-1-compute:fixed:sockets` (`BUNDLE_FIXED_VALUE`, "'sockets' is fixed to 2 in the bundle 'atlas-1-compute'.") |
| `platform: atlas-2, dimm_size: 32` | failed `BUNDLE_FIXED_VALUE` on `dimm_size`, and the population rule fails separately |

### templates

A parameterised rule, used with `use` / `with`. Described with examples in
[Rule language](rule-language.md#templates).

| Key | Type | Required | Meaning |
|---|---|---|---|
| `rule` | mapping | yes | The rule body; `{arg: name}` stands for a parameter. |
| `params` | mapping name → `{required, default, description}` | no | The parameters. |

### rules

A check on a configuration. The complete anatomy is in [Rule language](rule-language.md#rule-anatomy).
Global rules live in this section; product-specific ones in `products.rules`.

| Key | Meaning |
|---|---|
| `title`, `message`, `code` | Display and result texts. |
| `scope` | `resource` \| `server` \| `node` \| `socket` \| `group` \| `selection` \| `order`: what the rule judges. Reported in the result; it does not change evaluation. |
| `counts` | *Descriptive.* What is counted, in words. |
| `applies_to` | `{products, variants, operations, when}`. |
| `when`, `for_each`, `let`, `assert`, `steps` | The logic. |
| `kind`, `on_fail` | Outcome presets. An outcome of `requires_approval` (`kind: exception`, or `on_fail.outcome`) needs `on_fail.approval`, on the rule and on every step that declares it (`MISSING_KEY`). |
| `paths`, `suggest`, `expose` | Result decoration. |
| `use`, `with` | Template use. |
| `enabled` | `false` switches the rule off (it produces no result). |

### derivations

Compute values, order items, option changes and required confirmations from a configuration.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `applies_to` | `{products, variants, operations, when}` | no | Where the derivation applies. |
| `when` | expression | no | Extra condition. |
| `set` | mapping name → expression | no | Derived values; read as `$derived.<name>`. |
| `items` | list of items (below) | no | Order positions. |
| `options` | `{add, remove}` | no | Option ids added to or removed from the effective options. |
| `confirm` | `{message, required}` | no | A statement the user must acknowledge. `message` is required; `required` defaults to `true`. |
| `relevance` | list of `cost` \| `performance` \| `service` | no | Copied onto every change the derivation causes, so a client can say what a change affects. |

Item keys: `key` (required; a message template, so `"cluster-volume:{input.cluster}"` is allowed),
`quantity` (required expression), `sku`, `label`, `unit` (unit id), `scope`
(`instance` \| `member` \| `shared` \| `order`; only `shared` changes behaviour), `share_key`
(expression), `attrs` (mapping name → expression). An item has no `when`; put the condition on the
derivation.

Rules the engine follows (verified with a small catalog in which the derivation that uses
`$derived.cores` is listed *before* the one that sets it):

- Derivations are evaluated **in dependency order** (a derivation that reads `$derived.x` runs after the
  ones that set `x`), ties in name order — never in file order. A cycle, or a derivation that reads its
  own output, is `DERIVATION_CYCLE`.
- A derivation whose `when` is false is skipped; whose `when` cannot be decided gives a
  `needs_input`/`unresolved` check `derivation:<id>` (`DERIVATION_UNDETERMINED`) and marks the names it
  would set as unavailable.
- Two derivations that set the same name to different values make the name *ambiguous* and add the
  `unresolved` check `derivation:<name>:conflict` (`DERIVATION_CONFLICT`). Equal values are fine.
  Likewise for two different positions with the same item `key`.
- An item whose `quantity` is unavailable is kept with `quantity: null`, `status: unknown`, and a check
  `item:<key>` (`ITEM_QUANTITY`).
- A `shared` item whose `share_key` is already in the trusted `context.shared_existing` gets
  `status: existing`: it is not ordered again.
- A `confirm` that is `required` and not listed in the request's `confirmations` is `needs_input`
  (`CONFIRMATION_REQUIRED`, id `confirmation:<derivation>`).

Result of the verified run (`cpu` and `cluster` from the input):

| Request | `derived.values` | `items` (key: quantity, status) |
|---|---|---|
| `cpu: 2, cluster: c1` | `cores: 4` | `cpu: 4 new`, `vol:c1: 100 new` (`share_key: vol:c1`) |
| `cpu: 8` | `tier: {"$state": "ambiguous"}`, `cores: 16`; unresolved check `derivation:tier:conflict` | `cpu: 16 new` |
| `cpu: 5, cluster: c1` with `context.shared_existing: [vol:c1]` | `tier: big`, `cores: 10` | `cpu: 10 new`, `vol:c1: 100 existing` |
| nothing | `cores` and `tier` unavailable; `needs_input` checks `derivation:d-a`, `derivation:d-b`, `item:cpu` | `cpu: null unknown` |

### operations

Something a user can do with a configuration (`create`, `change`, `decommission`).

| Key | Type | Meaning |
|---|---|---|
| `from_states` | list of state ids | Lifecycle states the operation may start from. Omitted: any state. `none` means "a new configuration". Violation: `OPERATION_NOT_ALLOWED_IN_STATE`. |
| `required` | list of input paths | Values that must be present for this operation (`needs_input` `REQUIRED`). |
| `purposes` | list of window purposes | The availability windows that must be open: every `availability` entry of the product or selected variant whose `purpose` is listed is checked against the evaluation date (`WITHIN_WINDOW`, `OUTSIDE_WINDOW`; `EVALUATION_DATE_MISSING` when the date is absent). |
| `approvals` | list of approval type ids | Approvals always needed for this operation (a `requires_approval` check `operation:<id>:approval:<type>`). |
| `to_state` | text | The lifecycle state the operation leads to; returned as `target_state` in the result. |
| `exports` | list of export ids | Returned as `outputs` in the result. |
| `requires_existing` | boolean | The request must carry an existing configuration to compare with (`unresolved` `EXISTING_CONFIGURATION_MISSING`). |

An evaluation that names no operation is `needs_input` (`OPERATION_REQUIRED`) as soon as the catalog
has any; an operation not offered by the product is `OPERATION_NOT_OFFERED`.

### price_lists

A price list calculates an **estimate**. Its guiding rule: *a price or quantity that is not known is
reported as unknown, never as zero.*

| Key | Type | Required | Meaning |
|---|---|---|---|
| `currency` | text | yes | Currency label of every amount. |
| `rounding` | `{mode, digits, level}` | yes | `mode` is a [rounding mode](units-and-time.md#rounding), `digits` ≥ 0, `level` is `line` or `total`. |
| `items` | list of price items | yes | The positions. |
| `adjustments` | list | no | Surcharges and discounts. |
| `window` | window id | no | Period in which the list is valid. |
| `priority` | integer | no | Chooses between several valid lists. |
| `applies_to` | `{products, variants, operations, when}` | no | Which requests the list prices. |

**Price item**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `charge` | `one_time` \| `recurring` \| `usage` | yes | `recurring` and `usage` need a `period` (`MISSING_KEY`). |
| `model` | `flat` \| `per_unit` \| `graduated` \| `volume` | yes | How the amount is calculated. |
| `period` | text | for recurring/usage | `month`, `year`, ... — only used to group totals. |
| `when` | expression | no | The position applies only when true; undecidable: the position is unknown. |
| `quantity` | object (below) | for every model except `flat` | What is priced. |
| `amount` | expression | for `flat` | The fixed amount. |
| `unit_price` | expression | for `per_unit` | Price per priced unit. |
| `tiers` | list of `{up_to, unit_price, flat}` | for `graduated`, `volume` | `up_to` is required and `null` means open; only the last tier may be open, limits must rise (`INVALID_TIERS`). `flat` is an amount added per tier. |
| `minimum_charge` | number | no | Raises a lower amount (when the priced quantity is > 0). |
| `estimate` | boolean | no | Marks the position as an estimate. A `usage` charge and a `measured` or `forecast` basis make it one too. |
| `scope` | `instance` \| `member` \| `shared` \| `order` | no | Default `instance`. `shared` with a `share_key` found in `context.shared_existing` gives `status: included`, amount 0. |
| `share_key` | expression | no | Key of a shared resource. |

**`quantity`**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `basis` | `ordered` \| `provisioned` \| `measured` \| `billable` \| `forecast` | yes | What the number means. `measured` and `forecast` make the position an *estimate* (`assumptions` says so); the other values are labels. |
| `value` | expression | yes | The quantity. A quantity value is converted to `unit`. |
| `unit` | unit id | no | The unit priced. |
| `per` | number ≥ 0 | no | Size of one priced unit; default 1. A quantity of 190 GiB with `per: 100` is 1.9 units. |
| `rounding` | `{step, mode}` | no | Rounds the quantity to a multiple of `step` first; default mode `ceiling`. |
| `minimum` | number | no | A lower billable quantity is raised to this (an assumption is recorded). |
| `included` | number | no | Quantity subtracted from the billable amount (included in a base fee). |

Order of operations for one position: quantity → `rounding` → `minimum` → `included` → divided by `per`
→ model → `minimum_charge` → line rounding.

**Models** (verified with tiers `[{up_to: 100, unit_price: 2}, {up_to: null, unit_price: 1}]` and a
quantity of 150):

| Model | Amount |
|---|---|
| `flat` | `amount` |
| `per_unit` | units × `unit_price` |
| `graduated` | each band priced on its own: 100 × 2 + 50 × 1 = **250** |
| `volume` | the whole quantity at the price of the band that covers it: 150 × 1 = **150** |

A quantity that no tier covers (all tiers finite, quantity larger) makes the position `unknown`
("No price tier covers the quantity 150").

**Adjustment**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `kind` | `surcharge` \| `discount` | yes | |
| `base` | `subtotal` \| `running` \| `items` | yes | `subtotal`: sum of the positions before any adjustment; `running`: the total after earlier adjustments; `items`: only the positions listed in `items`. |
| `order` | integer | yes | Position in the sequence; must be unique in the list (`AMBIGUOUS_ORDER`). |
| `percent` or `amount` | expression | exactly one | Rate in percent, or a fixed amount. |
| `items` | list of price item ids | for `base: items` | Unknown ids are `UNKNOWN_REFERENCE`. |
| `charge` | `one_time` \| `recurring` \| `usage` \| `all` | no | Which totals it affects; default `all`. |
| `when` | expression | no | A false condition skips it; an undecidable one makes it `unknown`. |

An adjustment is applied separately to every `(charge, period)` total.

**Which list prices a request.** The lists whose `applies_to` matches are candidates. The date is
`context.pricing_date`, else `context.evaluation_date`. Result (`price`):

| Situation | `price` |
|---|---|
| no list applies to the product | `{completeness: "not_priced", lines: [], ...}` |
| a candidate's window cannot be decided (no date, or an event-relative bound without a confirmed event) | `completeness: unknown`, `unknown: [{code: PRICE_LIST_UNDETERMINED, ...}]` |
| none valid on the date | `NO_VALID_PRICE_LIST` |
| several valid | the one with the highest unique `priority`; otherwise `AMBIGUOUS_PRICE_LIST` (all of them must have a priority) |
| exactly one | its calculation |

**Result.** `price_list`, `currency`, `rounding`, `lines`, `adjustments`, `totals`, `completeness`
(`complete`: nothing unknown; `partial`: some positions unknown; `unknown`: none known), `unknown`
(list of `{code: UNKNOWN_POSITION, id, message}`), `assumptions`. A **line** has `status`
`calculated`, `estimate`, `included` or `unknown`; an unknown line has `amount: null`, a `reason` and
the `missing` paths. A **total** is `{charge, period, amount, status}` with status `calculated`,
`estimate` or `incomplete`.

> **Totals and unknown positions.** A total's `amount` is the sum of the positions that *were*
> calculated. When `status` is `incomplete` at least one position or adjustment was unknown and is not
> in the sum, so the amount is a lower bound — and it is `0` when nothing in that bucket was known.
> Always read `status` (and the line `status`) before using an amount.

The demo catalog has three lists: `list-2025` (window `prices-2025`, superseded), `list-2026` (window
`prices-2026`, current and open-ended) and `list-atlas` (no window — valid at any time). All three apply
to the operations `create` and `change` only.

Verified with the Nimbus virtual server (Gold, 4 vCPU, 16 GiB, one 40 GiB disk, `ha-pair` confirmed) and
the evaluation date 2026-06-01T10:00:00:

| Request and context | `price` |
|---|---|
| `create` | `list-2026`, `complete`. One-time: `setup` 150. Recurring: `compute` 100 and `memory` 96 (both for two instances), `storage` 5 (the minimum charge), `ha-coordination` 20; surcharge 39.2 on `compute` + `memory` (base 196); discount −26.02 on the running total 260.2 — a new order is quoted with the introductory discount; recurring total `234.18` |
| `change`, `events.provisioning_completed: {at: 2026-05-01, confirmed: true}` | `complete`; no `setup`; the event-relative window is open, so the discount applies: recurring total `234.18` |
| `change`, same event with `confirmed: false` (or no event at all) | `partial`; the discount is `unknown`; recurring total `260.2`, status `incomplete` |
| `change`, event dated four months ago (2026-02-01) | `complete`; the discount's `when` is false, so it is absent; recurring total `260.2` |
| no evaluation date | `completeness: unknown`, `PRICE_LIST_UNDETERMINED` ("The validity of the price list(s) list-2025, list-2026 cannot be decided.") |
| evaluation date 2024-06-01 | `NO_VALID_PRICE_LIST` |
| `pricing_date: 2025-03-01` | `list-2025`: `compute` 96, `memory` 96, recurring total `192` |
| operation `decommission` | `not_priced` — no list applies to the operation |
| product `atlas-server` (`platform: atlas-1`, `create`) | `list-atlas`, `complete`: `chassis` 4200, `modules` 1440, `hardware-support` 95; totals one-time `5640`, recurring `95` |

### forms

A form describes the wizard of a product: steps, groups, the place and widget of each field. Visibility,
editability, requiredness and the availability of every choice are evaluated by the engine
([API: the resolved form](api.md#the-resolved-form)); a client renders what it receives.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `steps` | list, at least 1 | yes | Wizard steps. |
| `applies_to` | `{products, operations}` | no | Which requests use the form (below). |
| `confirmations` | list of `{id, when, message, required}` | no | Extra statements to acknowledge; `id` and `message` required, `required` defaults to `true`, a false `when` hides it. |
| `result` | `{sections}` | no | Which result sections the client shows: any of `checks`, `derived`, `items`, `price`, `approvals`, `objects`. Default: `checks, derived, items, price, approvals`. |

**Step:** `id` (required), `groups` (required), `label`, `help`, `icon`, `visible` (boolean or expression).
**Group:** `id` (required), `fields` (required), `label`, `help`, `icon`, `columns` (integer ≥ 1, default 1),
`visible`. **Field entry:** a field name, or `{field (required), label, help, widget, span, presets,
placeholder, icon, visible, editable}`; `span` is the width in grid columns of the group. The pseudo
field `options` places the product's option picker.

Which form a request gets: the product's `form` if set; otherwise the **first form in load order**
(manifest file order, then position in the file) whose `applies_to` includes the product and the
operation (a missing list matches everything); otherwise an automatic one-step form listing every
field. Give a product its `form` explicitly, or keep `applies_to` disjoint, so no result depends on
that order.

Loader checks: a field named in the form must be declared by every product listed in `applies_to` (or be
`options`), and may appear only once (`UNKNOWN_REFERENCE`, `DUPLICATE_ID`).

#### Widgets

`widget` (on a field or on a form entry) is one of the values below. The engine gives no widget a
meaning of its own: it does not check that a widget fits the field's type (a `toggle` on a `string`
field loads), and the client decides how to draw it. What the engine does decide is the *default*
widget of a type and which data the form document delivers with a field. The table shows both; "suits"
means: the field delivers the data that widget needs.

| Widget | Default for | Suits | The form document delivers |
|---|---|---|---|
| `text` | `string`, `identifier`, `duration` | any scalar typed as text | `value` |
| `textarea` | — | `string` | `value` |
| `number` | `integer`, `decimal` | `integer`, `decimal` | `value`, `domain` |
| `quantity` | `quantity` | `quantity` | `value`, `unit`, `domain` |
| `select` | `enum`, `ref` | `enum`, `ref`, `boolean` | `choices` |
| `tiles` | — | `enum`, `ref`, `boolean`, and any field with `presets` or `domain.values` | `choices` |
| `cards` | — | `enum`, `ref` (choices with `label`, `description`, `icon`, `color`) | `choices` |
| `toggle` | `boolean` | `boolean` | `value` |
| `checkboxes` | `set`, `list` of non-objects, the `options` pseudo field | `set` or `list` of `enum` / `ref` | `choices`; for `options` also `groups` and `effective` |
| `chips` | — | `set` or `list` of `enum` / `ref` | `choices` |
| `date` | `date`, `datetime` | `date`, `datetime` | `value` |
| `repeater` | `list` of `object` | `list` of `object` | `item` (the entry's fields) |
| `readonly` | `computed` | `computed`, any display-only value | `value`; computed fields are never `editable` |

`choices` is delivered for fields of type `enum`, `ref`, `boolean`, a `list` or `set` of `enum` / `ref`,
and for any other field that has `presets` (or, failing that, `domain.values`). Each choice carries
`available`, `reasons` and `approval_required` ([API](api.md#the-resolved-form)). `object` fields report
the default widget `group`, which is not a value you can write.

### environments

Where a server runs. Used by `ref` fields (`source: {section: environments}`) and listed to clients.

| Key | Type | Meaning |
|---|---|---|
| `group`, `group_label` | text | Groups environments in selection lists. |
| `icon`, `color` | text | Display hints. |

### statuses

The lifecycle statuses of an inventory record.

| Key | Type | Meaning |
|---|---|---|
| `color` | text | Display hint. |
| `terminal` | boolean | The status ends the lifecycle. |
| `initial` | boolean | The status of a new configuration while it is still a request, i.e. until its workflow reaches a state with a `lifecycle_state`. |

The order of the list matters: the first status is the default of a new record of the plain inventory
(`POST /servers`, ingest) and of a configuration whose product has no workflow. A new configuration of a
product **with** a workflow gets the first status marked `initial: true` instead (the first status if
none is marked): a request is not "in operation" before its workflow says so. A workflow state's
`lifecycle_state` sets the record's status when it equals a status id; a `bind: status` field sets it
likewise.

```yaml
statuses:
  - {id: active, label: In operation, color: emerald}          # first: default of the plain inventory
  - {id: planned, label: Planned, color: violet, initial: true} # a saved request
  - {id: ordered, label: Ordered, color: sky}
  - {id: provisioning, label: Provisioning, color: amber}
  - {id: decommissioned, label: Decommissioned, color: zinc, terminal: true}
```

Verified with the demo catalog: a first save of a virtual server has `status: planned`; the transition
`order` (state `ordered`, `lifecycle_state: ordered`) sets `ordered`, `go-live` sets `active`.

### views

Tabular views of the stored inventory. Row expressions see `$row`, the stored record with its
configuration under `row.config`.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `kind` | `list` \| `detail` | yes | |
| `columns` | list of `{id, value, label, widget, color, width}` | no | `id` and `value` (expression) required. `widget` is `text`, `badge`, `chips`, `status` or `mono`; `color` is an expression; `width` is *descriptive*. |
| `search` | list of expressions | no | Values the free-text search matches. |
| `filters` | list of `{id, value, label}` | no | Filterable values. |
| `sections` | list of `{id, rows, label, icon}` | no | For a detail view; each row is `{label, value, visible}`. |

The service evaluates the first view of kind `list` for `GET /servers` (the `view` key of the answer:
per row the `cells`, `colors` (the column `color` expressions), `filters` and a lower-cased `search`
text; an expression that cannot be evaluated yields `null`) and the first view of kind `detail` for
`GET /servers/{id}` (sections of `{label, value}` rows; a row whose `visible` is false or cannot be
decided is left out, a value is rendered as text). `GET /catalog` carries only the **layout** of every
view — ids, labels, widgets, widths — never its expressions.

### roles

A catalog role is a name the catalog uses in workflows, approvals and exports. It **maps onto the
platform's permissions**; a catalog cannot invent access.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `grants` | `{permissions, roles}` | yes | An identity holds the catalog role when the platform allows it any listed permission, or it has any listed core role. |

```yaml
roles:
  - {id: reviewer, label: Technical reviewer,
     grants: {permissions: ["plugin:lyndrix.plugin.server_manager:server_manager:review"]}}
```

### approval_types

A kind of approval a check may need.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `decision` | `internal_decision` \| `external_evidence` \| `technical_confirmation` \| `acknowledgement` | yes | What kind of decision it records. `external_evidence` always needs an evidence reference. |
| `roles` | list of role ids, at least 1 | yes | Who may decide. |
| `evidence` | `required` \| `optional` \| `none` | no | Default `none`. `required` needs an evidence reference to grant. |
| `scope` | `{fields}` | no | The field paths the approval covers. A change to any of them invalidates it (status `stale`). Without `scope.fields` the approval covers the paths of the check that needs it, else the whole configuration. |
| `validity` | duration | no | Lifetime of a granted approval; afterwards it is `expired`. |
| `recheck_when` | expression | no | While a granted approval stands, a true or undecidable condition turns its status into `recheck`. |
| `self_approval` | boolean | no | Default `false`: the requester may not approve their own request, except for an `acknowledgement`. |

Status of an approval a configuration needs, after matching the recorded decisions on type, subject and
the fingerprint of the covered values: `none`, `rejected`, `stale` (granted for different values),
`expired`, `granted`, `recheck`. If several decisions match, **the highest of
`granted` > `expired` > `stale` > `rejected` > `none` wins** — a later rejection does not override an
earlier grant that is still valid. A granted approval turns the check that needed it into `passed`.

```yaml
approval_types:
  - id: oversize-approval
    label: Capacity approval for oversize memory
    decision: internal_decision
    roles: [capacity-manager]
    evidence: optional
    scope: {fields: [ram, vcpu, os_family, service_class]}
    validity: {amount: 30, unit: days}
  - id: budget-release
    decision: external_evidence      # decided elsewhere, only documented here
    roles: [order-desk]
    evidence: required
    scope: {fields: [cost_center]}
```

### workflows

The order process of a product.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `initial` | state id | yes | The state of a new instance. |
| `states` | list, at least 1 | yes | See below. |
| `transitions` | list | no | See below. |
| `deadlines` | list | no | See below. |

**State:** `id` (required), `label`, `final` (informational: reported in the workflow view), `editable` (default `true`: `false` makes the saved
configuration read-only in this state, answer `409 NOT_EDITABLE`), `lifecycle_state` (when the workflow
enters this state, the record's lifecycle state is set to this value), `expires: {after: <duration>,
to: <state>}` (both required: after the time in the state has passed, the instance counts as being in
`to`; chains of expiries are followed).

**Transition**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `id` | identifier | yes | |
| `from` | list of state ids, at least 1 | yes | |
| `to` | state id | yes | |
| `label`, `confirm` | text | no | Display text; `confirm` is a question the client should ask first. |
| `operations` | list of operation ids | no | The operations whose path this transition belongs to. For any other operation the transition is **not offered at all** (attempting it is `TRANSITION_NOT_AVAILABLE`). Omitted or empty: every operation. |
| `roles` | list of role ids | no | The actor needs one of them (`ROLE_REQUIRED`). |
| `requires.evaluation` | `none` \| `complete` \| `orderable` | no | The evaluation the transition needs: none, `completeness: complete`, or `orderable: true`. |
| `requires.approvals` | `none` \| `resolved` | no | `resolved`: every approval the evaluation needs must be `granted` (`APPROVAL_PENDING`; the message lists the open ones by the `label` of their approval type and their status in words, for example "Open approvals: Capacity approval for oversize memory (not decided)"). |
| `requires.evidence` | list of names | no | Evidence references that must be on file (`EVIDENCE_REQUIRED`). |
| `requires.events` | list of event ids | no | Events that must have a confirmed date (`EVENT_REQUIRED`). |
| `requires.when` | expression | no | Extra condition over `$input`, `$derived`, `$context` (`CONDITION_NOT_MET`, `CONDITION_UNDETERMINED`). Here `$input` is the evaluation's plain `values`, so a quantity is the mapping `{value, unit}`: write `$input.ram.value`. |
| `recheck` | boolean | no | Reported to clients as a hint. The service evaluates freshly before *every* transition regardless. |
| `record_events` | list of event ids | no | Events recorded with the transition's time (confirmed). |
| `lock` | list of field paths | no | Fields that become immutable after the transition (`409 LOCKED_FIELDS` on later saves). A path is compared exactly, nested paths such as `disks[0].role` included. |
| `actions` | list of `{type, name, export, message}` | no | `type` is `emit_event` (needs `name`), `export` (needs `export`) or `notify`. Nothing else exists; a failing action is reported and never undoes the transition. |

**Deadline**

| Key | Type | Required | Meaning |
|---|---|---|---|
| `id` | identifier | yes | |
| `starts_on` | event id | yes | The deadline starts when this event has a **confirmed** date. |
| `ends_on` | event id | no | The event the deadline waits for. Once it has a confirmed date that is not before the start, the deadline is settled: `met` if the event is on or before the due date, `missed` if it is later; `ended_at` carries the date. Without `ends_on` a deadline is never settled. |
| `duration` | duration | yes | |
| `requires` | expression | no | A prerequisite; until met the deadline is `not_started`. |
| `pause_when` | expression | no | While true (or undecidable) the status is `paused`. |
| `restart_on` | list of event ids | no | A later confirmed event restarts the deadline from that event. |
| `label` | text | no | |

Status of a deadline: `not_started` (event not confirmed, or prerequisite not met), `running`, `paused`,
`overdue` (now is after the due date), `met` / `missed` (the `ends_on` event happened in time / late),
`unknown` (an expression failed). See [Units and time](units-and-time.md#deadlines).

**One workflow, several operations.** A workflow instance starts in `initial` for every operation: a new
configuration, and again when a later operation starts on a stored one
([API](api.md#saving-a-configuration)). `operations` on a transition gives each operation its own path
through the same states. The demo catalog's `order-flow`:

| Operation | Path | Transitions of this operation only |
|---|---|---|
| `create` | `draft` → `review` → `reserved` → `ordered` → `active` | `reserve`, `order`, `go-live`, `cancel` |
| `change` | `draft` → `review` → `active` | `apply-change` |
| `decommission` | `draft` → `review` → `decommissioned` | `confirm-decommission`, `withdraw` (back to `active`) |

`submit` and `reject` carry no `operations` and belong to every path. Verified with the YAML test
`virtual-server-life-cycle`: in `draft` a new server is offered `submit` and `cancel`, a change only
`submit`, a decommissioning `submit` and `withdraw`; in `review` a change is offered `reject` and
`apply-change`; in `decommissioned` and `cancelled` nothing is offered.

The loader warns about states unreachable from `initial` (`UNREACHABLE_STATE`, following transitions and
expiries) and rejects unknown states in `initial`, `from`, `to` and `expires.to`.

```yaml
workflows:
  - id: order-flow
    label: Server life cycle
    initial: draft
    states:
      - {id: draft, label: Draft}
      - {id: review, label: Technical review, editable: false}
      - id: reserved
        label: Reserved
        editable: false
        expires: {after: {amount: 10, unit: business_days, calendar: business}, to: draft}
      - {id: ordered, label: Ordered, editable: false, lifecycle_state: ordered}
      - {id: active, label: In operation, lifecycle_state: active}
      - {id: decommissioned, label: Decommissioned, final: true, editable: false, lifecycle_state: decommissioned}
      - {id: cancelled, label: Cancelled, final: true, editable: false}
    transitions:
      - id: submit                         # every operation
        from: [draft]
        to: review
        roles: [requester]
        requires: {evaluation: complete}
        lock: [os_family, environment]
      - id: order                          # new server only
        operations: [create]
        from: [reserved]
        to: ordered
        roles: [order-desk]
        requires: {evaluation: orderable, approvals: resolved, evidence: [budget-release]}
        recheck: true
        record_events: [order_confirmed]
        confirm: "This places a binding order."
        actions:
          - {type: emit_event, name: order_placed}
          - {type: export, export: order-sheet}
      - id: apply-change                   # change of a server in operation
        operations: [change]
        from: [review]
        to: active
        roles: [reviewer]
        requires: {evaluation: orderable, approvals: resolved}
      - id: confirm-decommission           # decommissioning
        operations: [decommission]
        from: [review]
        to: decommissioned
        roles: [reviewer]
        requires: {approvals: resolved}
        record_events: [decommission_confirmed]
    deadlines:
      # Starts with the confirmed order, settled by the confirmed provisioning.
      - id: delivery
        label: Delivery period
        starts_on: order_confirmed
        ends_on: provisioning_completed
        duration: {amount: 10, unit: business_days, calendar: business}
      - id: data-deletion
        label: Data deletion
        starts_on: decommission_confirmed
        duration: {amount: 30, unit: days}
```

(Excerpt of [`examples/process.yml`](../../examples/process.yml); the full workflow also has `reject`,
`reserve`, `go-live`, `cancel` and `withdraw`.)

### exports

Declared output formats built from expressions. A profile cannot run programs.

| Key | Type | Required | Meaning |
|---|---|---|---|
| `format` | `json` \| `yaml` \| `csv` | yes | |
| `columns` | list of `{name, value, format}` | for `csv` | One cell per column. `format` is `{digits, unit, mode}`: a quantity is converted to `unit`, a number rounded to `digits` with `mode` and written with exactly that many decimals. |
| `document` | object template | for `json`/`yaml` without `columns` | Nested mappings and lists whose leaves are expressions. |
| `rows` | `{over, as, where}` | no | The collection that produces one row per entry (`over` is required). The entry is bound as `$<as>` (default `row`). Without `rows`, one row is produced. |
| `sort_by` | list of `{value, desc}` | no | Stable multi-key sort; the first entry is the primary key. Unavailable values sort after all others, and before them with `desc: true`. |
| `group_by` | expression | no | Group rows (first-seen order): the output becomes a list of `{group, rows}`. |
| `roles` | list of role ids | no | Who may use the export. Enforced by the service, not by the engine. Empty means everyone with read access (administrators always pass). |
| `exclude_classifications` | list of identifiers | no | Fields of these classifications are removed before any expression runs. |
| `delimiter` | text, one character | no | CSV delimiter; default `,`. |

CSV cells that are text and begin like a formula (`=`, `+`, `-`, `@`, tab) are written with a leading
`'` — except plain numbers such as `-12` or `3.50`; a line break inside a text cell becomes a space, so
one record stays on one line. Namespaces in an export: the usual roots, plus `$result` (the evaluation result), `$record`
and `$records` (stored records), and `$exported` — the field values that may be exported, under their
`export.name` (fields with `export.include: false` or an excluded classification are absent from both
`$input` and `$exported`). Inside `document`, only these root namespaces are usable; if the profile also
has `columns`, the rendered rows are added under the key `rows` unless the document has one. Unavailable
values nested in an exported structure become `null`.

```yaml
exports:
  - id: order-sheet
    format: csv
    roles: [order-desk, reviewer]
    rows: {over: $result.items, as: position}
    sort_by: [{value: $position.sku}]
    columns:
      - {name: server, value: $input.name}
      - {name: sku, value: $position.sku}
      - {name: quantity, value: $position.quantity}
  - id: configuration-document
    format: json
    exclude_classifications: [confidential]
    document:
      server: $input.name
      sizing: {vcpu: $input.vcpu, memory_gib: {magnitude: {value: $input.ram, unit: GiB}}}
      cost_center: $input.cost_center
```

For a `csv` profile `columns` is required, for `json`/`yaml` `document` or `columns`
(`MISSING_KEY`).

### tests

YAML tests that prove the catalog behaves. Keys, test kinds and every `expect` key are listed in
[Tests and tools](tests-and-tools.md#test-kinds).

## Merge and precedence rules

Conflicting definitions are never resolved by file order: a duplicate id is an error. The places where
one definition builds on another each have one fixed rule, listed below, followed by the few places
where the *order of a list* is meaningful.

| Situation | Rule |
|---|---|
| Two items with the same id in one section | Error `DUPLICATE_ID`. Nothing is merged or overridden. |
| A rule or template item key written on a rule that uses a template (`use` / `with`) | The keys written on the rule **replace** the template's keys as a whole: no deep merge, lists are not concatenated. `args` are merged (the rule's `with` values over the template's defaults). Exception worth knowing: a *step's* own `message` or `code` still takes precedence over the rule's `message` or `code` (a rule that uses `std.range` and sets `message:` keeps the template's per-step messages). |
| A template that uses another template | Expanded recursively up to depth 8; a cycle or deeper nesting is `TEMPLATE_CYCLE`. |
| `{arg: name}` in a template body | Replaced by the argument as plain data or expression; a single-key mapping `{arg: name}` is replaced wherever it stands. |
| A product that `extends` another | The parent is resolved first (chains work). `abstract` and `id` are not inherited and `extends` is dropped. Scalars and lists (`tags`, `operations`, `availability`, `variant_selection`, `label`, ...) written on the child **replace** the parent's. Mappings (`options`, `ui`, `attrs`, `objects`, `external_refs`) are merged one level deep, the child's keys winning (the child's `options.optional` replaces the parent's `options.optional`; the parent's `options.included` stays). `fields`, `variants`, `rules` and `compatibility` are merged **by id**: a child entry replaces the parent entry with the same id *as a whole* (no key-level merge); new ids are appended; the parent's order is kept. |
| A field `default`, a `default_expr`, a variant `defaults` | For a value the user left out: the variant is more specific than the field, so a variant's `defaults` entry replaces the field's `default` and its `default_expr`. A value the user gave always wins. |
| A variant `fixed` value | Replaces an absent value and a value that only came from a field default; a value the user entered that differs is the failed check `BUNDLE_FIXED_VALUE`. |
| Several variants match | `unique`: an error. `priority`: the highest `priority` if it is unique, else unresolved (`AMBIGUOUS_VARIANT`). |
| Several price lists are valid | The highest unique `priority`; else `AMBIGUOUS_PRICE_LIST`. |
| Several table rows match | The highest unique `priority` if the table says `on_overlap: priority`; otherwise rows must not overlap. |
| Parameter with several candidates | `resolution` decides; without it the value is ambiguous. |
| Derivations set the same name | Equal values are fine, different values are `DERIVATION_CONFLICT`. |
| Rule outcome: rule-level and step-level `kind` / `on_fail` | See [Rule language](rule-language.md#outcome-severity-and-effect): later levels override earlier ones; a `kind` on a step resets all three properties to that kind's preset before the step's `on_fail` is applied. |

Verified with this pair of products:

```yaml
products:
  - id: base
    abstract: true
    tags: [one, two]
    ui: {icon: cloud, color: cyan}
    operations: [create, change]
    fields:
      - {id: name, type: string, required: true}
      - {id: cpu, type: integer, domain: {values: [1, 2]}}
    options: {included: [m], optional: [p]}
    rules: [{id: r1, assert: true}, {id: r2, assert: true}]
  - id: child
    extends: base
    tags: [three]
    ui: {color: red}
    operations: [create]
    fields:
      - {id: cpu, type: integer, domain: {values: [4, 8]}}
      - {id: ram, type: integer}
    options: {optional: [z]}
    rules: [{id: r2, assert: false}, {id: r3, assert: true}]
```

The loaded `child` has `tags: [three]`, `ui: {icon: cloud, color: red}`, `operations: [create]`,
`options: {included: [m], optional: [z]}`, fields `name`, `cpu` (with `values: [4, 8]` only) and
`ram`, rules `r1`, `r2` (the child's) and `r3`, and neither `abstract` nor `extends`.

And with `size` (field default 8, variant default 16), `size2` (`default_expr: 8`, variant default 16),
`size3` (no default, variant default 16) and `n` (field default 2, variant `fixed: {n: 4}`), a request
that names only the variant's selector yields `size: 16`, `size2: 16`, `size3: 16`, `n: 4` and no failed
check; a request that gives `size: 1`, `size2: 1`, `size3: 1` and `n: 4` keeps those values.

### Where the order of a list matters

| Place | Rule |
|---|---|
| `statuses` | The first status is the default status of a new record; the first one marked `initial: true` is the status of a new configuration whose product has a workflow (see [statuses](#statuses)). |
| `forms` | The first form in load order that matches a product and operation (see [forms](#forms)). |
| `views` | The first view of kind `list` is the one evaluated for the inventory list. |
| `operations` | A configuration saved or opened without an operation keeps its stored operation while that operation still has a transition to take; otherwise (a new configuration, or a finished operation) it gets the first operation (in load order) whose `from_states` allows the record's lifecycle state ([API](api.md#saving-a-configuration)). |
| lists inside an item | `steps`, `tiers`, `fields`, `groups`: shown and evaluated in the order written. Rule steps stop at the first step that does not pass. |
| rules and derivations | Their *order of evaluation* does not change a verdict. Derivations run in dependency order; the order of checks in a result follows the catalog's load order. |

## Diagnostics

Every problem found while loading is a coded, located message: `severity`, `code`, `file`, `line`,
`path` (such as `products[2].variants[0]`) and a text. `python -m app.engine check` prints them; the API
returns them as objects (`code`, `severity`, `message`, `file`, `path`, `line`). A catalog with any
`error` is rejected; `warning` and `info` do not stop activation.

Diagnostics are collected stage by stage: (1) reading, structure and the references the schema finds;
(2) expansion of templates and inheritance; (3) the semantic checks and the reference check. A stage that
found an error ends the load, so later stages report only once the earlier ones are clean.

Each code in this table was triggered with a small catalog while this page was written.

| Code | Severity | Meaning |
|---|---|---|
| `DIRECTORY_MISSING` | error | The catalog directory does not exist. |
| `MANIFEST_MISSING` | error | No `catalog.yml` (see [Migration](migration.md) for catalogs written before schema 3). |
| `NO_ACTIVE_CATALOG` | error | (Service) A request arrived while no catalog is active. |
| `FILE_UNREADABLE` | error | A file cannot be read or is not UTF-8. |
| `YAML_SYNTAX`, `JSON_SYNTAX` | error | The file is not valid YAML / JSON. |
| `YAML_TOO_LARGE` | error | File larger than 2 MiB or more than 200 000 nodes. |
| `YAML_TOO_DEEP` | error | Nesting deeper than 48. |
| `YAML_ALIAS` | error | Anchors and aliases are not supported. |
| `YAML_MERGE_KEY` | error | Merge keys (`<<`) are not supported. |
| `YAML_KEY_TYPE` | error | A mapping key is not a scalar. |
| `DUPLICATE_KEY` | error | The same key appears twice in one mapping. |
| `YAML_NUMBER` | error | A number that is not finite (`.inf`, `.nan`). |
| `YAML_VALUE` | error | A value with a tag that cannot be constructed. |
| `INVALID_TYPE` | error | A value has the wrong type (text expected, list expected, ...). |
| `INVALID_VALUE` | error | A value outside its allowed set, length or minimum; a table range cell without `min`/`max`; a unit factor ≤ 0. |
| `INVALID_ID` | error | An identifier that does not match the id pattern. |
| `INVALID_DATE` | error | Not an ISO date. |
| `INVALID_MESSAGE` | error | A message placeholder with an unsupported format specification. |
| `MISSING_KEY` | error | A required key is missing, including the type-specific ones of [fields](#fields), a rule without `assert`/`steps`/`use`, a `requires_approval` outcome (also `kind: exception`) without `approval`, a test without `expect`, and a table row without a key value. |
| `UNKNOWN_KEY` | error | A key the section does not know (a typo). The message lists the known keys. |
| `AMBIGUOUS_DEFINITION` | error | Two things that exclude each other (`default` and `default_expr`; `assert` and `steps`; `value` and `candidates`; both or neither of `allow`/`deny`; both or neither of `percent`/`amount`). |
| `UNSUPPORTED_SCHEMA_VERSION` | error | `schema_version` is not 3. |
| `UNSUPPORTED_CAPABILITY` | error | `requires` lists a capability this engine lacks. |
| `INVALID_WINDOW` | error | `valid_from` not before `valid_until`, or a window with `from` after `until`. |
| `TOO_MANY_FILES` | error | More than 200 registered files. |
| `PATH_OUTSIDE_CATALOG` | error | A manifest path leaves the catalog directory. |
| `DUPLICATE_FILE` | error | A file is registered twice. |
| `FILE_MISSING` | error | A required registered file does not exist. |
| `OPTIONAL_FILE_MISSING` | info | A file registered with `required: false` does not exist. |
| `UNREGISTERED_FILE` | warning | A `.yml`/`.yaml`/`.json` file in the directory is not in the manifest and is ignored. |
| `UNKNOWN_SECTION` | error | A section name that does not exist. |
| `SECTION_NOT_REGISTERED` | error | A file contains a section the manifest did not register for it. |
| `RESERVED_ID` | error | An id starting with `std.`. |
| `DUPLICATE_ID` | error | An id defined twice (also: a field, variant, rule, transition, state, price item declared twice in its owner). |
| `UNKNOWN_REFERENCE` | error | A reference to an id that does not exist in its section (including an unknown parameter, definition, window, table, calendar, unit, event, template, state, price item). |
| `TEMPLATE_CYCLE` | error | A template uses itself, directly or through others, or is nested deeper than 8. |
| `UNKNOWN_ARGUMENT` | error | `with:` names a parameter the template does not have. |
| `MISSING_ARGUMENT` | error | A required template parameter has no value and no default. |
| `INHERITANCE_CYCLE` | error | A product extends itself through its parents. |
| `INVALID_INTERVAL` | error | `min` above `max`, a `step` ≤ 0, or a `step` with neither a constant `min` nor a `step_base`. |
| `DUPLICATE_VALUE` | error | A discrete value, enum value or dimension value listed twice. |
| `COMPUTATION_CYCLE` | error | Computed fields depend on each other. |
| `AMBIGUOUS_VARIANTS` | error | Two variants can match the same selection and priorities do not separate them. |
| `CONTRADICTION` | error | Options both offered and excluded; an option that requires and excludes the same option, itself, or (indirectly) what it excludes. |
| `TABLE_TOO_LARGE` | error | More than 1500 rows. |
| `AMBIGUOUS_TABLE` | error | Rows can match the same keys without distinct priorities. |
| `INVALID_PATTERN` | error | A format pattern that is invalid, too long, or has back-references, look-around or nested unbounded repetition. |
| `UNRESOLVED_CONFLICT` | warning | A parameter has several candidates and no resolution. |
| `UNRESOLVED_BASIS` | warning | A parameter or rule is marked `disputed` or `open`. |
| `DEFINITION_CYCLE` | error | Definitions refer to each other. |
| `UNDECLARED_FIELD` | error | An object's `data` has a key its type does not declare. |
| `RESERVED_KEY` | error | A type used by an object declares a field named `id`, `type` or `label`. |
| `DERIVATION_CYCLE` | error | Derivations depend on each other, or one reads its own output. |
| `INVALID_TIERS` | error | A tier list where a non-last tier is open or limits do not rise. |
| `AMBIGUOUS_ORDER` | error | Two adjustments of one price list share an `order`. |
| `UNREACHABLE_STATE` | warning | A workflow state cannot be reached from the initial state. |
| `EXPR_TOO_LARGE` | error | An expression with more than 2000 nodes, or an infix text longer than 600 characters. |
| `EXPR_TOO_DEEP` | error | An expression nested deeper than 40. |
| `INVALID_EXPRESSION` | error | An operator mapping with more or fewer than one key, or an infix text that does not parse or uses a construct outside the language. |
| `UNKNOWN_OPERATOR` | error | An operator that does not exist ([Operator reference](operators.md)). |
| `INVALID_ARGUMENT` | error | Wrong number or name of an operator's arguments; a missing required named argument; an unknown rounding mode or duration unit; `avg` without `empty`. |
| `INVALID_REFERENCE` | error | A `$reference` whose first segment is neither a namespace nor a variable in scope. |
| `CATALOG_TEST_FAILED` | error | `activation.run_tests` is on and a test failed; the message names the test. |

Evaluation-time codes (the `code` of a check in a result, and the `code` of an entry in `errors`) are
listed in [Rule language](rule-language.md#codes-of-the-evaluation).
