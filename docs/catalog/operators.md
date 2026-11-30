# Operator reference

Generated from the operator registry (`python -m app.engine operators`). An operator that is not listed here does not exist; using one is a catalog error.

## Logic

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `all` | 1–n operands | True when every operand is true. False wins over unavailable operands. | `{all: [{ge: [$input.cpu, 2]}, {le: [$input.cpu, 64]}]}` |
| `any` | 1–n operands | True when at least one operand is true. True wins over unavailable operands. | `{any: [{eq: [$input.os, linux]}, {eq: [$input.os, bsd]}]}` |
| `coalesce` | 1–n operands | First operand that is available and not null. | `{coalesce: [$input.ram, $product.defaults.ram]}` |
| `if` | `when`, `then`, `else` (optional) | Conditional value. An unavailable condition makes the result unavailable. | `{if: {when: {gt: [$input.cpu, 8]}, then: large, else: small}}` |
| `implies` | 2 operands | `a implies b`: true unless a is true and b is false. | `{implies: [$input.encrypted, {is_set: $input.key_id}]}` |
| `let` | `vars`, `in` | Bind names for the body. Later bindings may use earlier ones. | `{let: {vars: {total: {mul: [$input.count, $input.size]}}, in: {le: [$total, 512]}}}` |
| `not` | single operand | Negation; an unavailable operand stays unavailable. | `{not: {eq: [$input.tier, basic]}}` |

## Value states

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `is_empty` | single operand | True when the value is explicitly null or an empty string/list. | `{is_empty: $input.note}` |
| `is_missing` | single operand | True when the value was never given (key absent). | `{is_missing: $input.note}` |
| `is_not_applicable` | single operand | True when the value was declared not applicable. | `{is_not_applicable: $input.note}` |
| `is_set` | single operand | True when the value is available and not null. | `{is_set: $input.note}` |
| `is_unknown` | single operand | True when the value was declared unknown. | `{is_unknown: $input.note}` |

## Comparison

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `between` | `value`, `min` (optional), `max` (optional), `min_inclusive` (optional), `max_inclusive` (optional) | Range test with explicit bound semantics. Bounds are inclusive unless stated; a null bound is open. | `{between: {value: $input.ram, min: 4, max: 64, max_inclusive: false}}` |
| `eq` | 2 operands | Equality. Quantities are compared after unit conversion. | `{eq: [$input.os, linux]}` |
| `ge` | 2 operands | Greater than or equal (inclusive bound). | `{ge: [$input.ram, 64]}` |
| `gt` | 2 operands | Strictly greater than. | `{gt: [$input.ram, 64]}` |
| `le` | 2 operands | Less than or equal (inclusive bound). | `{le: [$input.ram, 64]}` |
| `lt` | 2 operands | Strictly less than. | `{lt: [$input.ram, 64]}` |
| `ne` | 2 operands | Inequality. | `{ne: [$input.tier, basic]}` |

## Sets

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `difference` | 2 operands | Elements of the first list that are not in the second. | `{difference: [$input.options, $product.included]}` |
| `distinct` | single operand | The list without duplicates. | `{distinct: {map: {over: $input.disks, as: d, value: $d.product}}}` |
| `in` | 2 operands | Membership: is the first operand an element of the second? | `{in: [$input.os, [linux, bsd]]}` |
| `intersection` | 2 operands | Elements present in both lists (order of the first). | `{intersection: [$input.protocols, $product.protocols]}` |
| `intersects` | 2 operands | True when both lists share at least one element. | `{intersects: [$input.tags, [restricted, legacy]]}` |
| `not_in` | 2 operands | Negated membership. | `{not_in: [$input.region, [north, south]]}` |
| `subset` | 2 operands | True when every element of the first list is in the second. | `{subset: [$input.protocols, [nfs, smb]]}` |
| `union` | 1–n operands | Distinct elements of all lists. | `{union: [$input.tags, [managed]]}` |
| `unique` | single operand | True when the list has no duplicate elements. | `{unique: {map: {over: $input.disks, as: d, value: $d.mount}}}` |

## Data access

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `def` | single operand | A named, reusable expression from the `definitions` section. | `{def: total_disk_capacity}` |
| `dimension` | `dimension`, `value`, `field` (optional) | A value of a declared dimension (its label, attrs, …), or one field of it. Unknown value → missing. | `{dimension: {dimension: os-family, value: $input.os_family, field: attrs.kernel}}` |
| `entries` | single operand | A mapping as a list of `{key, value}` objects (sorted by key). | `{entries: $product.limits}` |
| `get` | 2–3 operands | Field of a mapping or element of a list, with an optional default. | `{get: [$row.limits, $input.os, null]}` |
| `has` | 2 operands | True when a mapping has the key. | `{has: [$row.limits, $input.os]}` |
| `literal` | single operand | The operand as plain data, without evaluating it. | `{literal: {note: "$ not a reference"}}` |
| `lookup` | `section`, `id`, `field` (optional) | A catalog object by section and id (optionally one field of it). Unknown id → missing. | `{lookup: {section: options, id: $input.backup, field: retention_days}}` |
| `object` | single operand | Build a mapping; every value is an expression. | `{object: {name: $input.name, cores: $input.cpu.count}}` |
| `param` | single operand | A catalog parameter. An unresolved conflict between candidate values is unavailable. | `{param: max_disks_per_server}` |
| `ref` | single operand | Reference by path (same as the `$path` short form). | `{ref: input.cpu.count}` |

## Collections

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `count` | one list, or `over`, `as` (optional), `where` (optional) | Number of elements (optionally only those matching `where`). | `{count: {over: $input.disks, as: d, where: {eq: [$d.tier, fast]}}}` |
| `count_distinct` | one list, or `over`, `as` (optional), `value`, `where` (optional) | Number of different values. | `{count_distinct: {over: $input.disks, as: d, value: $d.product}}` |
| `filter` | `over`, `as` (optional), `where` | Elements for which `where` is true. | `{filter: {over: $input.disks, as: d, where: {eq: [$d.tier, fast]}}}` |
| `first` | one list, or `over`, `as` (optional), `where` (optional) | First element (matching `where`), or null when there is none. | `{first: {over: $input.disks, as: d, where: {eq: [$d.role, system]}}}` |
| `flatten` | single operand | One list out of a list of lists. | `{flatten: {map: {over: $input.nodes, as: n, value: $n.disks}}}` |
| `group_by` | `over`, `as` (optional), `key` | Group elements by a key → list of `{key, items}` in first-seen order. | `{group_by: {over: $input.disks, as: d, key: $d.product}}` |
| `len` | single operand | Length of a list, mapping or string. | `{len: $input.disks}` |
| `list` | 0–n operands | A list literal (same as writing a YAML list). | `{list: [1, 2, 3]}` |
| `map` | `over`, `as` (optional), `value`, `where` (optional) | One value per element. | `{map: {over: $input.disks, as: d, value: $d.size}}` |
| `sort` | `over`, `as` (optional), `by`, `desc` (optional) | Elements ordered by a key (stable; `desc: true` reverses). | `{sort: {over: $input.disks, as: d, by: $d.size, desc: true}}` |

## Quantifiers

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `every` | `over`, `as` (optional), `satisfy`, `where` (optional) | True when all elements satisfy the condition (true for an empty list). | `{every: {over: $input.disks, as: d, satisfy: {le: [$d.size, 2048]}}}` |
| `exactly` | `over`, `as` (optional), `satisfy`, `where` (optional), `count` (optional) | True when exactly `count` elements (default 1) satisfy the condition. | `{exactly: {over: $input.disks, as: d, satisfy: {eq: [$d.role, boot]}, count: 1}}` |
| `none` | `over`, `as` (optional), `satisfy`, `where` (optional) | True when no element satisfies the condition. | `{none: {over: $input.disks, as: d, satisfy: {eq: [$d.tier, retired]}}}` |
| `some` | `over`, `as` (optional), `satisfy`, `where` (optional) | True when at least one element satisfies the condition. | `{some: {over: $input.disks, as: d, satisfy: {eq: [$d.role, boot]}}}` |

## Arithmetic

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `abs` | single operand | Absolute value. | `{abs: {sub: [$input.ram, $existing.ram]}}` |
| `add` | 1–n operands | Sum of the operands. Quantities must share a dimension. | `{add: [$input.system_disk, $input.data_disk]}` |
| `div` | 2 operands | Quotient `a / b` (exact decimal). Two quantities of one dimension give a plain ratio. | `{div: [$input.ram, $input.cpu]}` |
| `mod` | 2 operands | Remainder of `a / b` (sign of the dividend). | `{eq: [{mod: [$input.ram, 4]}, 0]}` |
| `mul` | 1–n operands | Product. At most one operand may be a quantity. | `{mul: [$input.sockets, $input.cores_per_socket]}` |
| `neg` | single operand | Negation. | `{neg: $input.offset}` |
| `ratio` | 2 operands | Ratio of two values (alias of `div`). | `{ratio: [$input.ram, $input.cpu]}` |
| `round` | `value`, `digits` (optional), `step` (optional), `mode` (optional) | Rounding with an explicit mode (half_up, half_even, half_down, up, down, ceiling, floor) to `digits` or to a multiple of `step`. | `{round: {value: $input.size, step: 10, mode: ceiling}}` |
| `sub` | 2 operands | Difference `a - b`. | `{sub: [$input.ram, $existing.ram]}` |

## Aggregation

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `avg` | `over`, `as` (optional), `value` (optional), `where` (optional), `weight` (optional), `empty` | Average with declared semantics: `weight` for a weighted mean and a mandatory `empty` policy (`null` or `zero`). | `{avg: {over: $input.nodes, as: n, value: $n.load, empty: "null"}}` |
| `max` | one list, or `over`, `as` (optional), `value` (optional), `where` (optional) | Largest element of a list (null for an empty list). | `{max: {over: $input.disks, as: d, value: $d.size}}` |
| `min` | one list, or `over`, `as` (optional), `value` (optional), `where` (optional) | Smallest element of a list (null for an empty list). | `{min: {over: $input.disks, as: d, value: $d.size}}` |
| `sum` | one list, or `over`, `as` (optional), `value` (optional), `where` (optional) | Sum of a list (0 for an empty list). One unavailable element makes the sum unavailable. | `{sum: {over: $input.disks, as: d, value: $d.size}}` |

## Strings

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `concat` | 1–n operands | Join values into one string (bounded length). | `{concat: [$input.prefix, "-", $input.index]}` |
| `contains` | 2 operands | Substring test (for lists use `in`). | `{contains: [$input.name, test]}` |
| `ends_with` | 2 operands | Suffix test. | `{ends_with: [$input.fqdn, .example.test]}` |
| `lower` | single operand | Lower-case form. | `{lower: $input.os}` |
| `matches_format` | `value`, `format` | True when the string matches a format declared in the catalog (`formats`). | `{matches_format: {value: $input.hostname, format: hostname}}` |
| `starts_with` | 2 operands | Prefix test. | `{starts_with: [$input.name, app-]}` |
| `upper` | single operand | Upper-case form. | `{upper: $input.code}` |

## Units

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `convert` | `value`, `to` | Convert a quantity to another unit of the same dimension. | `{convert: {value: $input.disk, to: GiB}}` |
| `magnitude` | `value`, `unit` | The plain number of a quantity expressed in the given unit. | `{magnitude: {value: $input.ram, unit: GiB}}` |
| `qty` | 2 operands | A quantity literal: `[amount, unit]`. | `{qty: [16, GiB]}` |

## Dates and windows

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `date` | single operand | Parse an ISO date or date-time. | `{date: "2031-01-01"}` |
| `date_add` | `date`, `amount`, `unit`, `calendar` (optional) | Add a duration. Units: minutes, hours (elapsed), days, weeks, calendar_months, years, business_days (needs `calendar`). | `{date_add: {date: {event_date: order_confirmed}, amount: 10, unit: business_days, calendar: standard}}` |
| `date_diff` | `from`, `to`, `unit`, `calendar` (optional) | Duration from `from` to `to` in the given unit (whole units; hours/minutes exact). | `{date_diff: {from: {event_date: go_live}, to: {evaluation_date: null}, unit: calendar_months}}` |
| `evaluation_date` | single operand | The frozen date of this evaluation (never the system clock). | `{evaluation_date: null}` |
| `event_date` | single operand | Confirmed date of a lifecycle event; unavailable while it is missing or unconfirmed. | `{event_date: provisioning_completed}` |
| `in_window` | `window`, `at` (optional) | Is an instant (default: the evaluation date) inside a declared window? Unavailable when a bound depends on a missing event. | `{in_window: {window: order_window_gen2}}` |

## Tables

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `table_lookup` | `table`, `keys`, `field` (optional) | The single table row matching the keys. No row → null; several rows without a deciding priority → ambiguous (never first match). | `{table_lookup: {table: sizing, keys: {cpu: $input.cpu, os: $input.os}, field: ram_max}}` |
| `table_rows` | `table`, `keys` (optional) | All table rows matching the given keys (keys may be partial). | `{table_rows: {table: sizing, keys: {os: $input.os}}}` |

## Relations

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `members` | `group`, `role` (optional) | Members of a group this configuration belongs to (trusted context), optionally only one role. | `{members: {group: $input.cluster, role: node}}` |

## History

| Operator | Arguments | Meaning | Example |
|---|---|---|---|
| `changed` | single operand | True when a field differs between the existing and the requested configuration. | `{changed: ram}` |
| `delta` | single operand | Requested value minus existing value of a numeric field. | `{delta: ram}` |

