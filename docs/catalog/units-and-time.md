# Units and time

Two things in a configuration are easy to get subtly wrong: numbers that carry a unit, and dates. The
engine models both explicitly. This page defines exactly what a unit, a quantity, a decimal, a rounding
mode, a date, a window bound, a duration and a deadline mean. Syntax of the sections involved is in
[Catalog format](catalog-format.md); the expression operators are in the [Operator reference](operators.md).

## Contents

- [Units](#units)
- [Quantity arithmetic](#quantity-arithmetic)
- [Decimals](#decimals)
- [Rounding](#rounding)
- [Time](#time)
- [Windows](#windows)
- [Duration units](#duration-units)
- [Calendars](#calendars)
- [Events](#events)
- [Deadlines](#deadlines)

## Units

A catalog declares every unit it uses in the `units` section:

```yaml
units:
  - {id: GiB, dimension: data, factor: 1073741824}
  - {id: TiB, dimension: data, factor: 1099511627776}
  - {id: vcpu, dimension: virtual-cpu}
  - {id: core, dimension: physical-core}
```

| Concept | Definition |
|---|---|
| **dimension** | A free name for what a unit measures. Units of one dimension convert into each other; units of different dimensions never do. |
| **factor** | The size of one unit in the dimension's base unit (default 1, must be > 0). `1 TiB = 1 × 1099511627776 / 1073741824 GiB = 1024 GiB`. |
| **canonical unit** | The `unit` a `quantity` field declares. Domains, intervals and price quantities are expressed in it. |
| **original unit** | The unit the value was entered in. A quantity keeps it: `ram: 1 TiB` is stored and returned as `{"value": 1, "unit": "TiB"}`, not as `1024 GiB`. |

**Conversion only inside a dimension.** A `vcpu` and a physical `core` are different dimensions on
purpose; converting between them is the error `UNIT_MISMATCH` (`cannot convert core (physical-core) to
vcpu (virtual-cpu)`). If a catalog really treats them alike, it declares both in one dimension.

**Accepted input for a `quantity` field** (checked with a field `ram` of unit `GiB` and a domain of
1–2048 GiB):

| Input | Stored as | Note |
|---|---|---|
| `"16 GiB"` | `{value: 16, unit: GiB}` | number and unit separated by a space |
| `{value: 16, unit: GiB}` | same | |
| `16` | `{value: 16, unit: GiB}` | a bare number is taken in the canonical unit |
| `"16"` | `{value: 16, unit: GiB}` | so is numeric text |
| `"1.5 TiB"` | `{value: "1.5", unit: TiB}` | original unit kept; a non-integral decimal is a string in JSON |
| `"16GiB"` | unknown + failed `FIELD_TYPE` | no space: not a number |
| `"4 vcpu"` | unknown + failed `UNIT_MISMATCH` | another dimension than `GiB` |
| `"4 parsec"` | unknown + failed `UNKNOWN_UNIT` | undeclared unit |
| `true`, `{value: 16}` | unknown + failed `FIELD_TYPE` | |
| `"3 TiB"` | stored; failed `OUTSIDE_DOMAIN` | 3072 GiB is above 2048 GiB: the domain is judged after conversion |

"Unknown + failed" means: the value is replaced by an unavailable *unknown* value and the check named is
reported (the rest of the evaluation continues, see [Rule language](rule-language.md#value-states)).

A `unit` elsewhere in a catalog means: on a `parameter`, the value becomes a quantity in that unit; on
a derivation item, a label for the quantity (no conversion); on a price `quantity`, the value is
converted to it before pricing; on an export column `format`, the value is converted to it.

## Quantity arithmetic

A quantity is a decimal amount plus a unit. The operators follow these rules (every row was
evaluated, with the units `GiB`, `TiB`, `vcpu`, `core` declared):

| Expression | Result |
|---|---|
| `add [{qty: [1, TiB]}, {qty: [512, GiB]}]` | `{value: 1.5, unit: TiB}` — same dimension; the result is in the **first** operand's unit |
| `sub [{qty: [1, TiB]}, {qty: [512, GiB]}]` | `{value: 0.5, unit: TiB}` |
| `mul [{qty: [8, GiB]}, 3]` | `{value: 24, unit: GiB}` — at most one operand may be a quantity |
| `mul [{qty: [8, GiB]}, {qty: [2, GiB]}]` | error `UNIT_MISMATCH` (cannot multiply two quantities) |
| `div [{qty: [1, TiB]}, {qty: [512, GiB]}]` | `2` — two quantities of one dimension give a plain ratio |
| `div [{qty: [10, GiB]}, 4]` | `{value: 2.5, unit: GiB}` |
| `div [4, {qty: [2, GiB]}]` | error `UNIT_MISMATCH` (a number divided by a quantity) |
| `div [1, 0]` | error `DIVISION_BY_ZERO` |
| `eq [{qty: [1024, GiB]}, {qty: [1, TiB]}]` | `true` — compared after conversion |
| `lt [{qty: [512, GiB]}, {qty: [1, TiB]}]` | `true` |
| `eq [{qty: [8, GiB]}, 8]` | error `UNIT_MISMATCH` (a quantity with a plain value) |
| `add [{qty: [8, GiB]}, 2]` | error `UNIT_MISMATCH` |
| `add [{qty: [2, vcpu]}, {qty: [2, core]}]` | error `UNIT_MISMATCH` (`cannot convert core (physical-core) to vcpu (virtual-cpu)`) |
| `qty [1, parsec]` | error `UNKNOWN_UNIT` |
| `convert {value: {qty: [1, TiB]}, to: GiB}` | `{value: 1024, unit: GiB}` |
| `magnitude {value: {qty: [2048, GiB]}, unit: TiB}` | `2` — the plain number in the given unit |
| `magnitude {value: {qty: [1, GiB]}, unit: TiB}` | `0.0009765625` |
| `round {value: {qty: [13, GiB]}, step: 10, mode: ceiling}` | `{value: 20, unit: GiB}` |

Practical consequence: to compare a quantity field with a number, put the number in a unit
(`{qty: [8, GiB]}`) or take the magnitude (`{magnitude: {value: $input.ram, unit: GiB}}`).

Errors in this table are *technical errors* ([Rule language](rule-language.md#technical-errors)): they
appear in the result's `errors` list, never as a passed or failed check.

Aggregation: `sum` and `avg` accumulate in the unit of the first element (`sum` of `1 GiB` and `1 TiB` is `1025 GiB`); `sort` compares after converting to the unit of the first key; `min` and `max` compare after conversion and return the original element in its own unit (the `max` of `1 GiB`, `1 TiB`, `3 GiB` is `{value: 1, unit: TiB}`).

## Decimals

The engine has no floating-point numbers.

- A number with a fraction in a catalog or a request is read as an **exact decimal**: `0.1` is
  `0.1`, and `add [0.1, 0.2]` is `0.3` (verified), `eq [{add: [0.1, 0.2]}, 0.3]` is `true`.
- Arithmetic uses Python's decimal arithmetic with its default context: 28 significant digits, ties
  rounded to even. `div [1, 3]` is `0.3333333333333333333333333333` (verified). Division is
  therefore exact only when the quotient terminates within 28 digits.
- In JSON results a decimal with no fractional part is an integer (`50`), any other decimal is a
  **string** (`"12.5"`, `"0.1"`), so that no consumer's float parser can distort it. Quantities are
  `{"value": <number or string>, "unit": "GiB"}`.
- Test comparison treats `12.5`, `"12.5"` and `12.50` as equal ([Tests and tools](tests-and-tools.md#how-numbers-are-compared)).

## Rounding

Rounding is never implicit: wherever a number is rounded, the mode is declared (or the documented
default applies).

| Mode | Rule |
|---|---|
| `half_up` | Ties go away from zero. |
| `half_even` | Ties go to the even neighbour. |
| `half_down` | Ties go towards zero. |
| `up` | Always away from zero. |
| `down` | Always towards zero. |
| `ceiling` | Towards positive infinity. |
| `floor` | Towards negative infinity. |

`round` with `digits: 0` (every cell was computed with the engine):

| Mode | 2.5 | 3.5 | -2.5 | 2.4 | 2.6 | -2.4 |
|---|---|---|---|---|---|---|
| `half_up` | 3 | 4 | -3 | 2 | 3 | -2 |
| `half_even` | 2 | 4 | -2 | 2 | 3 | -2 |
| `half_down` | 2 | 3 | -2 | 2 | 3 | -2 |
| `up` | 3 | 4 | -3 | 3 | 3 | -3 |
| `down` | 2 | 3 | -2 | 2 | 2 | -2 |
| `ceiling` | 3 | 4 | -2 | 3 | 3 | -2 |
| `floor` | 2 | 3 | -3 | 2 | 2 | -3 |

and `round {value: 1.005, digits: 2, mode: half_up}` is `1.01` (a decimal, not a float: no binary
representation error).

Where rounding is configured:

| Place | Setting | Default |
|---|---|---|
| operator `round` | `digits` (count of decimals) or `step` (a multiple, may be a quantity), `mode` | `half_up` |
| price list | `rounding: {mode, digits, level}`; `level: line` rounds every position and adjustment, `level: total` only the totals; totals are always rounded at the end | none (required) |
| price quantity | `rounding: {step, mode}` rounds the quantity to a multiple of `step` before pricing | `ceiling` |
| export column | `format: {digits, mode, unit}`; the number is written with exactly `digits` decimals | `half_up` |
| message placeholder | `{x:.2f}` uses Python's number formatting, not these modes | — |

A `step` rounds to a multiple of the step: `round {value: 12.5, step: 5}` is `15` (verified).

## Time

Rules never ask the system clock. Every evaluation carries one explicit **evaluation date**
(`context.evaluation_date`), frozen for the whole evaluation; `{evaluation_date: null}` reads it and
windows use it unless another instant is named. The service sets it to the current UTC time (to the
second) for every request; the CLI and the tests take it from the request's `context`.

| Concept | Definition |
|---|---|
| **date** | A calendar day, `2031-06-01`. |
| **datetime** | An instant, `2031-06-01T10:30:00`. Time zones do not exist inside the engine: an ISO value with a zone (`Z`, `+02:00`) is converted to UTC and the zone dropped. |
| **date vs datetime** | When a date meets a datetime in a comparison, the date means **the start of that day (00:00)**. A `date` field cuts a datetime to its day; a `datetime` field keeps a plain date as given. |
| **no date arithmetic with operators** | `+`, `-` and the other arithmetic operators do not accept dates: `add [{date: "2031-01-01"}, 1]` is the error `TYPE_MISMATCH` ("dates take no part in arithmetic — use date_add / date_diff"). Comparisons (`lt`, `ge`, `between`, `eq`) do accept dates. |
| **missing evaluation date** | A window check without an evaluation date is `unresolved` (`EVALUATION_DATE_MISSING`); `{in_window}` is an unavailable value. The engine never substitutes "now". |

Accepted text for a date or datetime: ISO 8601 (`2031-06-01`, `2031-06-01T10:30:00`,
`2031-06-01T10:30:00Z`). Anything else is `INVALID_DATE`.

## Windows

A window (`windows` section) says when something is allowed, sold, priced or supported. It has a
`purpose`, a `from` and an `until` bound, and two flags: `from_inclusive` (default `true`) and
`until_inclusive` (default `false`). A bound is open (`null`), a fixed date, or relative to an event.

A **date** used as a bound means the start of that day. So the window

```yaml
- {id: w-default, purpose: new_order, from: 2031-01-01, until: 2032-01-01}
```

contains every instant from `2031-01-01T00:00:00` up to, but not including, `2032-01-01T00:00:00` —
the whole of 2031. To include the last day of the old period instead, either end one day later or set
`until_inclusive: true` (which then includes only the instant `2032-01-01T00:00:00` itself).

Boundary table (verified with `in_window` for four windows over the same dates; `T` inside, `F` outside):

| Instant | default | `from_inclusive: false` | `until_inclusive: true` | `until: null` |
|---|---|---|---|---|
| 2030-12-31T23:59:59 | F | F | F | F |
| **2031-01-01T00:00:00** | **T** | **F** | T | T |
| 2031-06-01T12:00:00 | T | T | T | T |
| 2031-12-31T23:59:59 | T | T | T | T |
| **2032-01-01T00:00:00** | **F** | F | **T** | T |
| 2032-01-01T00:00:01 | F | F | F | T |

(The windows: `from: 2031-01-01, until: 2032-01-01`, with the flag named in the column header; the last
column has `until: null`.)

**Event-relative bounds.** A bound `{event: provisioning_completed, offset: {amount: 3, unit:
calendar_months}}` is the event's date shifted by the offset. It needs a *confirmed* date: while the
event has none, the bound has no basis and the engine does not guess. A window with one such bound still
answers `false` when its other, known bound already excludes the instant; otherwise it is an
unavailable value (a check using it becomes `unresolved`). Verified with the window `from: {event: go_live},
until: {event: go_live, offset: {amount: 3, unit: calendar_months}}` and the event dated 2031-01-31:

| Context | `in_window` |
|---|---|
| event confirmed, evaluation date 2031-04-01 | `true` |
| event confirmed, evaluation date 2031-04-30 | `false` — the end is 2031-01-31 + 3 calendar months = 2031-04-30, exclusive |
| event confirmed, evaluation date 2030-12-01 | `false` — before the start |
| event given as a bare date `go_live: 2031-01-31` | same as confirmed |
| `{at: 2031-01-31, confirmed: false}` | unavailable (*unknown*: the date is not confirmed) |
| `{confirmed: true}` without `at` | unavailable (*missing*) |
| no `go_live` entry | unavailable (*missing*: the event has not happened) |
| no evaluation date | unavailable (*missing*) |

Windows are used by product and variant `availability` (checked by an operation's `purposes`), by price
lists (`window`) and by `{in_window: {window: <id>[, at: <expression>]}}`.

**A closed window says when it is open.** When an availability window does not contain the evaluation
date, the failed check `OUTSIDE_WINDOW` names the window (its id and, if it has one, its `label`) and
its period, and carries the period as `window: {id, from, until, until_inclusive}` (`null` for an open
or unresolvable bound). A bound at midnight is written as a date. Verified with the demo catalog:

| Request | Message of the check |
|---|---|
| Bronze virtual server on 2027-07-01 (variant window `sales-bronze`, 2025-01-01 … 2027-07-01) | "Not available for 'new_order' on 2027-07-01: window 'sales-bronze' (Bronze phase-out) — it ran from 2025-01-01 until 2027-07-01 (end exclusive)." |
| Atlas server on 2025-02-01 (window `sales-atlas`, from 2025-03-01, open end) | "Not available for 'new_order' on 2025-02-01: window 'sales-atlas' (Atlas sales) — it opens on 2025-03-01." |
| virtual server at 2024-12-31T12:00:00 (window `sales-gen2`, from 2025-01-01, open end) | "Not available for 'new_order' on 2024-12-31 12:00:00: window 'sales-gen2' (Generation 2 sales) — it opens on 2025-01-01." |

A window that is still to open and has an end reads "it opens on … and runs until … (end exclusive)";
with `until_inclusive: true` the note is "end inclusive". On 2027-06-30 the Bronze variant is still
orderable — `until` is the first instant outside.

## Duration units

A duration is `{amount, unit[, calendar]}`; `date_add` and `date_diff` take the same units. Units
(`timecalc.DURATION_UNITS`):

| Unit | `date_add` | `date_diff` (whole units unless noted) |
|---|---|---|
| `minutes`, `hours` | Elapsed time. `amount` may be fractional. The result is a datetime (a date counts as 00:00). | Exact (may be fractional): `2031-06-02T10:00` → `2031-06-02T11:30` is `1.5` hours. |
| `days` | Calendar days; `amount` must be a whole number. A date stays a date, a datetime a datetime. | Difference of the calendar days (times are ignored). `2031-06-10` → `2031-06-02` is `-8`. |
| `weeks` | 7 calendar days; whole `amount`. | Whole weeks, truncated toward zero (like months). |
| `calendar_months` | Keeps the day of the month and **clamps to the last day of a shorter month**; whole `amount`, may be negative. | Whole months: the month difference, reduced by one when the shifted start would pass the end. |
| `years` | 12 calendar months. A leap day clamps: `2032-02-29 + 1 year` is `2033-02-28`. | Whole months ÷ 12, truncated toward zero. |
| `business_days` | Needs a `calendar`. Counts working days after the start date; the start day itself is never counted, whether or not it is a working day (a Saturday plus 1 business day is the Monday). The result is a date. | Working days in `(start, end]`; negative when `end` is before `start`. Needs a `calendar`. |

A fractional `amount` for `days`, `weeks`, `calendar_months`, `years` or `business_days` is the error
`INVALID_DURATION`; `business_days` without a calendar is `CALENDAR_REQUIRED`; an unknown unit is
`UNKNOWN_DURATION_UNIT` (and, in a catalog, an `INVALID_ARGUMENT` at load time).

Verified, with a calendar `business` (Monday to Friday, holiday 2031-05-01):

| Expression | Result |
|---|---|
| 2031-01-31 + 1 `calendar_months` | 2031-02-28 |
| 2031-03-31 + 1 `calendar_months` | 2031-04-30 |
| 2031-01-31 + (-1) `calendar_months` | 2030-12-31 |
| 2032-02-29 + 1 `years` | 2033-02-28 |
| 2031-06-02 + 10 `days` | 2031-06-12 |
| 2031-06-02 + 2 `weeks` | 2031-06-16 |
| 2031-06-02 + 36 `hours` | 2031-06-03T12:00:00 |
| 2031-06-02T10:00:00 + 90 `minutes` | 2031-06-02T11:30:00 |
| 2031-04-30 + 1 `business_days` | 2031-05-02 (1 May is a holiday) |
| 2031-04-30 + 2 `business_days` | 2031-05-05 |
| 2031-06-07 (a Saturday) + 1 `business_days` | 2031-06-09 |
| 2031-06-02 + 1 `business_days`, no calendar | `CALENDAR_REQUIRED` |
| 2031-06-02 + 1.5 `days` | `INVALID_DURATION` ("'days' needs a whole number, got 1.5") |
| 2031-01-31 → 2031-02-28 in `calendar_months` | 1 |
| 2031-01-31 → 2031-02-27 in `calendar_months` | 0 |
| 2031-01-15 → 2033-01-14 in `years` | 1 |
| 2031-06-02 → 2031-06-20 in `weeks` | 2 |
| 2031-06-02 → 2031-06-10 in `days` | 8 |
| 2031-06-02 → 2031-06-10 in `business_days` | 6 |
| 2031-04-30 → 2031-05-02 in `business_days` | 1 |

## Calendars

A calendar (`calendars` section) is a set of working weekdays (`working_days`, default Monday to Friday)
plus explicit non-working dates (`holidays`). It is referenced by name (`calendar: business`) wherever
`business_days` are used: in `date_add` / `date_diff`, in a duration (`validity` of an approval type,
`expires.after` of a state, `duration` of a deadline) and in a window offset. A calendar with no
working day is an error; business-day calculations beyond 40 000 days are `LIMIT_CALENDAR`.

## Events

An event (`events` section) is a lifecycle point whose date matters: `order_confirmed`,
`provisioning_completed`. Its date is **trusted context**: it comes from the stored lifecycle of the
configuration (recorded by a workflow transition's `record_events`, or by an administrator through
`POST /configurations/{id}/events`), never from the request body.

`context.events.<id>` takes one of these forms; `{event_date: <id>}` and event-relative windows and
deadlines read it:

| Entry | Meaning |
|---|---|
| `{at: 2031-06-02, confirmed: true}` | A confirmed date. |
| `2031-06-02` (a bare date) | Shorthand for a confirmed date. |
| `{at: 2031-06-02, confirmed: false}` | A date that is **not confirmed**: unavailable, kind *unknown*. |
| `{confirmed: true}` or `at: null` | No date: unavailable, kind *missing*. |
| no entry | The event has not happened: unavailable, kind *missing*. |

So an unconfirmed or absent date is **no basis**: a delivery period does not start with a saved draft but
with the confirmed order, and a rule that needs the date becomes `unresolved` rather than guessing.
Verified with the window above and with `{event_date: go_live}`.

## Deadlines

A deadline (in a workflow) is a period that starts with an event and has a status at any moment.

```yaml
deadlines:
  - id: delivery
    label: Delivery period
    starts_on: order_confirmed
    ends_on: provisioning_completed
    duration: {amount: 10, unit: business_days, calendar: business}
```

| Key | Meaning |
|---|---|
| `starts_on` | The event that starts the deadline. Until it has a **confirmed** date, the status is `not_started`. |
| `ends_on` | The event the deadline waits for (optional). Once it has a **confirmed** date that is not before the start, the deadline is settled and stays so: `met` when the event is on or before `due_at`, `missed` when it is later; `ended_at` is the event's date. An unconfirmed or absent date settles nothing. |
| `duration` | Added to the start with the rules of [Duration units](#duration-units) to get `due_at`. |
| `requires` | A condition (over `$input` and `$context`). Until it is true the status is `not_started` ("The prerequisites of this deadline are not met."); an undecidable condition counts as not met. |
| `pause_when` | While true **or undecidable** the status is `paused` (the due date is still reported). |
| `restart_on` | Events; the latest confirmed one that is later than the start becomes the new start (`restarted_by` names it). |

Status: `not_started`, `running`, `paused`, `overdue`, `met`, `missed`, `unknown` (an expression raised
an error). A settled deadline (`met` / `missed`) is no longer `paused` or `overdue`, whatever the
evaluation date. `overdue` means the evaluation instant is **after** `due_at`. A date-valued `due_at` is the start of
that day, so a deadline due on `2031-06-05` is `running` for an evaluation date of exactly
`2031-06-05` but `overdue` for `2031-06-05T10:00:00` (the service evaluates with a datetime).

Verified with a calendar whose holiday is 2031-06-04 and four deadlines started by `confirmed` on
2031-06-02:

| Deadline | Setup | Result |
|---|---|---|
| `plain` | 5 `business_days` | `started_at` 2031-06-02, `due_at` 2031-06-10 (3, 5, 6, 9 and 10 June are the five working days) |
| `gated` | 3 `days`, `requires: {eq: [$input.budget, true]}` | `running` with `budget: true`; `not_started` without it |
| `pausable` | `pause_when: {eq: [$input.paused, true]}` | `paused` with `paused: true` **and** when `paused` is not given |
| `restartable` | `restart_on: [reopened]`, `reopened` confirmed 2031-06-04 | `started_at` 2031-06-04, `due_at` 2031-06-07, `restarted_by: reopened` |
| any | no `confirmed` event | `not_started`, reason "event 'confirmed' has not happened" |
| any | `{at: 2031-06-02, confirmed: false}` | `not_started`, reason "the date of event 'confirmed' is not confirmed" |
| `gated`, evaluation date 2031-06-05 / 2031-06-06 | | `running` / `overdue` |

The same behaviour is exercised by the demo catalog's workflow test `order-workflow-happy-path`: the
order is confirmed on 2026-06-01 (a Monday; no holiday in between), so the ten business days end on
2026-06-15 — `deadlines: {delivery: not_started}` before the order, then `running` on 2026-06-04, then
`overdue` on 2026-06-19. The second deadline of the demo workflow, `data-deletion` (30 `days` after
`decommission_confirmed`, no `ends_on`), is `running` eight days after a decommissioning confirmed on
2027-03-02 and `overdue` on 2027-04-05 (test `virtual-server-life-cycle`).

Settling, verified with the demo deadline `delivery` (started 2026-06-01, `due_at` 2026-06-15):

| `provisioning_completed` | Result |
|---|---|
| confirmed 2026-06-08 | `status: met`, `ended_at` 2026-06-08 |
| confirmed 2026-06-15 (the due date itself) | `status: met` |
| confirmed 2026-06-17 | `status: missed`, `ended_at` 2026-06-17 — also for any later evaluation date |
| not confirmed, evaluation date 2026-06-16 | `overdue` |
